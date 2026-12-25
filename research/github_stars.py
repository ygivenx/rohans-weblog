"""Stars gained in the edition window, and who else noticed the project.

GitHub AI Trending ranks by stars gained. A mention in the week's cached
newsletters or HackerStack discussions raises a project. Nothing here judges
quality: that stays a filter in blog.github_roundup.
"""

import html
import logging
import re
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone as dt_timezone
from http.client import HTTPException
from urllib.parse import quote, unquote, urlsplit
from urllib.request import Request, urlopen

from django.utils import timezone

logger = logging.getLogger(__name__)

NEWSLETTER_BOOST = 0.5
DISCUSSION_BOOST = 0.5
TRENDING_LANGUAGES = (
    "",
    "python",
    "typescript",
    "javascript",
    "rust",
    "go",
    "c++",
    "jupyter-notebook",
)
MAX_HYDRATE = 200
MAX_MEASURE = 300
WORKERS = 6

_REPO_URL = re.compile(
    r"(?<![\w.-])github\.com/([a-z0-9-]{1,39}/[a-z0-9_.-]{1,100})", re.IGNORECASE
)
_TRENDING_REPO = re.compile(r"<h2\b.*?\bhref=\"/([\w.-]+/[\w.-]+)\"", re.DOTALL)
_TRENDING_GAIN = re.compile(r"([\d,]+)\s+stars\s+(?:today|this week|this month)")


def rank_score(repo):
    """Stars gained, raised by half for each database that mentions the project."""
    boost = 1.0
    if repo.newsletter_mentions:
        boost += NEWSLETTER_BOOST
    if any(d.get("in_window") for d in repo.hackerstack_discussions):
        boost += DISCUSSION_BOOST
    return round((repo.stars_gained or 0) * boost, 2)


# --- candidates -----------------------------------------------------------


def parse_trending(page):
    """Return {owner/repo: stars gained} from a github.com/trending page."""
    rows = {}
    for block in page.split("<article")[1:]:
        block = block.split("</article>", 1)[0]
        repo = _TRENDING_REPO.search(block)
        gain = _TRENDING_GAIN.search(html.unescape(block))
        if repo and gain:
            rows[repo.group(1).lower()] = int(gain.group(1).replace(",", ""))
    return rows


def fetch_trending(*, since_days=7, warnings=None):
    """Candidates, with the gains GitHub shows. Star history replaces these."""
    period = "daily" if since_days <= 1 else "weekly" if since_days <= 7 else "monthly"
    rows = {}
    for language in TRENDING_LANGUAGES:
        path = f"/{quote(language, safe='')}" if language else ""
        url = f"https://github.com/trending{path}?since={period}"
        request = Request(url, headers={"User-Agent": "RohansWeblogGitHubRoundup/2.0"})
        try:
            with urlopen(request, timeout=20) as response:
                rows.update(parse_trending(response.read().decode("utf-8", "replace")))
        except (OSError, HTTPException, ValueError) as exc:
            logger.warning("GitHub Trending page failed (%s): %s", language, exc)
    if not rows and warnings is not None:
        warnings.append("GitHub Trending pages gave no candidates")
    return rows


def repo_slugs(text):
    from blog.github_index import project_key

    found = set()
    for match in _REPO_URL.findall(unquote(text or "")):
        if key := project_key(match.rstrip(".")):
            found.add(key)
    return found


def load_newsletters(first_day, last_day):
    """Cached newsletters received in the window, with click trackers decoded."""
    from blog.intake import _decode_substack_redirect_v2
    from blog.models import NewsletterEmail

    letters = []
    for row in NewsletterEmail.objects.filter(
        received_date__range=(first_day, last_day)
    ).values("sender", "sender_email", "subject", "body", "links"):
        links = [
            unquote(_decode_substack_redirect_v2(str(link)) or str(link))
            for link in row["links"] or []
        ]
        text = f"{row['subject']}\n{row['body']}"
        letters.append(
            {
                "sender": (row["sender_email"] or row["sender"]).strip().lower(),
                "text": text,
                "links": links,
                "slugs": repo_slugs(" ".join([text, *links])),
            }
        )
    return letters


def discussed_slugs(window_start, window_end):
    from hackerstack.models import Evidence

    slugs = set()
    for url in (
        Evidence.objects.filter(
            published_at__range=(window_start, window_end),
            resource__is_active=True,
            resource__url__icontains="github.com/",
        )
        .exclude(resource__llm_relevant=False)
        .values_list("resource__url", flat=True)
        .distinct()
    ):
        slugs |= repo_slugs(url)
    return slugs


def fetch_repositories(slugs, *, token=None, budget=None, warnings=None):
    """Load repositories that search did not return."""
    from blog import github_roundup as github

    def load(slug):
        return github._candidate_from_search_item(
            github._github_get_json_with_backoff(
                f"{github.GITHUB_API_BASE}/repos/{slug}",
                token=token,
                allow_404=True,
                label=f"GitHub repository ({slug})",
                budget=budget,
            ),
            discovery_reason="star_gain",
        )

    results = _each(load, list(slugs)[:MAX_HYDRATE], "repository lookups", warnings)
    return [repo for repo in results.values() if repo]


# --- stars gained ---------------------------------------------------------


def gain_from_history(weeks, first_day, last_day, *, requested):
    """Sum the daily counts inside the window. None means the data is unusable.

    Fewer weeks than requested means the history reaches the project's creation.
    """
    if not isinstance(weeks, list) or not weeks:
        return None
    total = 0
    earliest = None
    for week in weeks:
        try:
            start = datetime.fromtimestamp(week["week"], tz=dt_timezone.utc).date()
            days = [int(n) for n in week["days"]]
        except (KeyError, TypeError, ValueError, OverflowError, OSError):
            return None
        earliest = min(earliest or start, start)
        for offset, count in enumerate(days):
            if first_day <= start + timedelta(days=offset) <= last_day:
                total += count
    return total if earliest <= first_day or len(weeks) < requested else None


def measure_star_gains(
    candidates,
    *,
    first_day,
    last_day,
    token=None,
    budget=None,
    warnings=None,
    fallback=None,
):
    """Set stars_gained from GitHub's daily star history, one request per project.

    `fallback` holds the gains shown on GitHub Trending for the same window. It
    fills in for a failed lookup, so an outage can't drop the week's top projects.
    """
    from blog import github_roundup as github

    fallback = fallback or {}

    today = timezone.now().astimezone(dt_timezone.utc).date()
    pending = []
    for repo in candidates:
        repo.stars_gained = None
        created = github._parse_iso_dt(repo.created_at)
        if created and created.date() > last_day:
            repo.stars_gained = 0
        elif created and created.date() >= first_day and last_day >= today:
            # Everything a project launched in this window has, it gained in it.
            repo.stars_gained = repo.stars
        elif repo.stars:
            pending.append(repo)
        else:
            repo.stars_gained = 0

    limit = MAX_MEASURE
    if budget is not None:
        limit = min(limit, budget.measurement_capacity())
    if len(pending) > limit and warnings is not None:
        warnings.append(
            f"Star history checked for {limit} of {len(pending)} candidates"
        )
    # GitHub returns newest weeks first, so a backdated edition needs more of them.
    weeks = min(30, max(0, (today - first_day).days) // 7 + 2)

    def measure(repo):
        return gain_from_history(
            github._github_get_json_with_backoff(
                f"{github.GITHUB_API_BASE}/repos/{repo.owner}/{repo.name}"
                f"/stargazers/history?per_page={weeks}",
                token=token,
                allow_404=True,
                label=f"GitHub star history ({repo.full_name})",
                budget=budget,
            ),
            first_day,
            last_day,
            requested=weeks,
        )

    by_key = {repo.canonical_key: repo for repo in pending[:limit]}
    gains = _each(
        lambda key: measure(by_key[key]), by_key, "star history lookups", warnings
    )
    for key, gain in gains.items():
        by_key[key].stars_gained = gain
    measured = sum(gain is not None for gain in gains.values())
    filled = 0
    for repo in pending:
        if repo.stars_gained is None and repo.canonical_key in fallback:
            repo.stars_gained = fallback[repo.canonical_key]
            filled += 1
    if filled and warnings is not None:
        warnings.append(f"Used GitHub Trending's own star gain for {filled} projects")
    if measured * 2 < len(by_key) and not filled:
        # Ranking what is left would publish only the projects launched this week.
        raise github.GitHubRoundupError(
            f"Star history worked for only {measured} of {len(by_key)} projects"
        )
    return measured


def _each(call, keys, label, warnings):
    """Run bounded requests. One failed project never blocks the others."""
    from blog.github_roundup import GitHubRoundupError

    results = {}
    failed = 0

    def attempt(key):
        try:
            return key, call(key), None
        except GitHubRoundupError as exc:
            return key, None, exc

    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        for key, value, error in pool.map(attempt, list(keys)):
            if error:
                failed += 1
                logger.warning("GitHub %s failed for %s: %s", label, key, error)
            else:
                results[key] = value
    if failed and warnings is not None:
        warnings.append(f"{failed} {label} failed")
    return results


# --- cross-references -----------------------------------------------------


def name_pattern(repo):
    """Match a project by name in prose, but only when the name is unmistakable.

    `VoiceStudio` or `gemini-skills` can stand alone. A plain word like `orca`
    or `plugins` counts only right after its owner.
    """
    name = repo.name
    words = [w for w in re.split(r"[-_.]", name) if w]
    compound = len(words) > 1 and len(name) >= 8
    camel = len(name) >= 6 and re.search(r"[a-z][A-Z]", name)
    flags = 0 if camel and not compound else re.IGNORECASE
    if compound or camel:
        body = re.escape(name)
    else:
        body = rf"{re.escape(repo.owner)}(?:'s|’s)?[\s/]{{1,2}}{re.escape(name)}"
    return re.compile(rf"(?<![\w/.-]){body}(?![\w-])", flags)


def _homepage_prefix(repo):
    """The project's own site, when its address carries the project's name."""
    parts = urlsplit(repo.homepage or "")
    host = (parts.hostname or "").removeprefix("www.")
    name = re.sub(r"[^a-z0-9]", "", repo.name.lower())
    if len(name) < 4 or name not in re.sub(r"[^a-z0-9]", "", host):
        return ""
    return host


def _links_to(links, host):
    for link in links:
        try:
            if (urlsplit(link).hostname or "").removeprefix("www.") == host:
                return True
        except ValueError:
            continue
    return False


def match_newsletters(candidates, letters):
    """Count distinct newsletters that link to or clearly name each project."""
    for repo in candidates:
        pattern = name_pattern(repo)
        host = _homepage_prefix(repo)
        repo.newsletter_mentions = len(
            {
                letter["sender"]
                for letter in letters
                if repo.canonical_key in letter["slugs"]
                or pattern.search(letter["text"])
                or (host and _links_to(letter["links"], host))
            }
        )


def match_discussion_titles(candidates, window_start, window_end):
    """Add Hacker News and Lobsters threads that name a project but link elsewhere."""
    from blog.intake import clean_public_url
    from hackerstack.models import Evidence

    rows = list(
        Evidence.objects.filter(
            published_at__range=(window_start, window_end),
            kind="submission",
            resource__is_active=True,
        )
        .exclude(resource__llm_relevant=False)
        .order_by("-points", "id")
        .values(
            "source", "title", "discussion_url", "points", "comments", "published_at"
        )
    )
    for repo in candidates:
        if any(d.get("in_window") for d in repo.hackerstack_discussions):
            continue
        pattern = name_pattern(repo)
        row = next((r for r in rows if pattern.search(r["title"])), None)
        url = clean_public_url(row["discussion_url"]) if row else ""
        if not url:
            continue
        found = {
            "source": "Hacker News" if row["source"] == "hn" else "Lobsters",
            "title": row["title"][:160],
            "url": url,
            "date": row["published_at"].astimezone(dt_timezone.utc).date().isoformat(),
            "points": row["points"] or 0,
            "comments": row["comments"] or 0,
            "in_window": True,
        }
        repo.hackerstack_discussions = [found, *repo.hackerstack_discussions][:2]


def gather(candidates, *, ref_date: date, since_days, token, budget, warnings):
    """Widen the candidate list, attach cross-references, then measure star gains."""
    from blog import github_roundup as github

    start, end = github._edition_window_bounds(ref_date, since_days)
    letters = load_newsletters(start.date(), end.date())
    if not letters:
        warnings.append("No cached newsletters in this window to cross-reference")
    trending = fetch_trending(since_days=since_days, warnings=warnings)

    mentions = defaultdict(int)
    for letter in letters:
        for slug in letter["slugs"]:
            mentions[slug] += 1
    discussed = discussed_slugs(start, end)
    known = {repo.canonical_key: repo for repo in candidates}
    # Alternate sources so a long list from one can't use up the lookups.
    queues = [
        sorted(trending, key=lambda s: (-trending[s], s)),
        sorted(mentions, key=lambda s: (-mentions[s], s)),
        sorted(discussed),
    ]
    missing = {}
    for position in range(max(map(len, queues))):
        for queue in queues:
            if position < len(queue) and queue[position] not in known:
                missing[queue[position]] = True
    for repo in fetch_repositories(
        missing, token=token, budget=budget, warnings=warnings
    ):
        known.setdefault(repo.canonical_key, repo)

    pool = list(known.values())
    match_newsletters(pool, letters)
    github.lookup_hackerstack_corroboration(
        pool, ref_date=ref_date, since_days=since_days
    )
    match_discussion_titles(pool, start, end)

    flagged = set(trending) | set(mentions) | discussed
    pool.sort(
        key=lambda r: (
            r.canonical_key not in flagged and not r.newsletter_mentions,
            -trending.get(r.canonical_key, 0),
            -r.stars,
            r.canonical_key,
        )
    )
    # Trending always describes the seven days up to now.
    today = timezone.now().astimezone(dt_timezone.utc).date()
    same_window = since_days == 7 and end.date() >= today
    measured = measure_star_gains(
        pool,
        fallback=trending if same_window else None,
        first_day=start.date(),
        last_day=end.date(),
        token=token,
        budget=budget,
        warnings=warnings,
    )
    if pool and not measured and not any(r.stars_gained for r in pool):
        raise github.GitHubRoundupError("Could not measure stars gained")
    return pool, {
        "newsletters": len(letters),
        "trending_candidates": len(trending),
        "star_histories": measured,
    }
