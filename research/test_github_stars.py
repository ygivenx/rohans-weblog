import io
import json
from datetime import date, datetime, timezone as dt_timezone
from unittest.mock import patch
from urllib.error import HTTPError

from django.test import TestCase

from blog.github_roundup import (
    GitHubApiBudget,
    GitHubRoundupError,
    RepoCandidate,
    score_repository_signals,
)
from blog.models import NewsletterEmail
from hackerstack.models import Evidence, Resource
from research import github_stars as stars

FIRST, LAST = date(2026, 12, 18), date(2026, 12, 24)


def week(day, days):
    start = datetime(day.year, day.month, day.day, tzinfo=dt_timezone.utc)
    return {"week": int(start.timestamp()), "total": sum(days), "days": days}


# December 13 and 20 were Sundays.
HISTORY = [
    week(date(2026, 12, 20), [10, 20, 30, 40, 50, 0, 0]),
    week(date(2026, 12, 13), [900, 900, 900, 900, 900, 3, 4]),
]


def repo(full_name, total=5000, **kwargs):
    owner, name = full_name.split("/")
    kwargs.setdefault("created_at", "2024-01-01T00:00:00Z")
    return RepoCandidate(
        full_name=full_name,
        owner=owner,
        name=name,
        html_url=f"https://github.com/{full_name}",
        stars=total,
        **kwargs,
    )


def newsletter(sender, body="", links=(), day=date(2026, 12, 22)):
    return NewsletterEmail.objects.create(
        message_id=f"{sender}-{day}-{body[:20]}",
        received_date=day,
        sender_email=sender,
        body=body,
        links=list(links),
    )


class StarGainTests(TestCase):
    def measure(self, repos, respond, **kwargs):
        with patch("blog.github_roundup.urlopen", side_effect=respond) as opened:
            stars.measure_star_gains(
                repos, first_day=FIRST, last_day=LAST, warnings=[], **kwargs
            )
        return opened

    def test_only_days_inside_the_window_count(self):
        def gain(weeks, requested=2):
            return stars.gain_from_history(weeks, FIRST, LAST, requested=requested)

        self.assertEqual(gain(HISTORY), 157)
        self.assertIsNone(gain([]))
        self.assertIsNone(gain([{"week": "x"}]))
        # Too short a page is unusable, but a new project has no earlier weeks.
        self.assertIsNone(gain(HISTORY[:1], requested=1))
        self.assertEqual(gain(HISTORY[:1]), 150)

    def test_one_failed_project_is_left_unmeasured(self):
        good, bad = repo("acme/good"), repo("acme/bad")

        def respond(request, timeout):
            if "/bad/" in request.full_url:
                raise HTTPError(request.full_url, 422, "no", {}, io.BytesIO(b""))
            self.assertIn("/stargazers/history?per_page=", request.full_url)
            return io.BytesIO(json.dumps(HISTORY).encode())

        self.measure([good, bad], respond)
        self.assertEqual(good.stars_gained, 157)
        self.assertIsNone(bad.stars_gained)
        score_repository_signals([bad], ref_date=LAST)
        self.assertTrue(bad.exclusion_reason)

    def test_measuring_leaves_requests_for_inspection(self):
        budget = GitHubApiBudget(is_authenticated=True, core_max_requests=20)
        repos = [repo(f"acme/project-{i}") for i in range(30)]
        opened = self.measure(
            repos,
            lambda *a, **k: io.BytesIO(json.dumps(HISTORY).encode()),
            budget=budget,
        )
        self.assertEqual(opened.call_count, 10)
        self.assertGreaterEqual(budget.enrichment_capacity(), 3)

    def test_trending_page_parsing(self):
        page = """
        <article class="Box-row"><a href="/sponsors/acme">Sponsor</a>
          <h2 class="h3"><a data-x="1" href="/Acme/Orca" class="Link">Acme / Orca</a></h2>
          <a href="/Acme/Orca/stargazers">12,000</a> <span>1,204 stars this week</span>
        </article><article><h2><a href="/a/b">b</a></h2></article>"""
        self.assertEqual(stars.parse_trending(page), {"acme/orca": 1204})


class CrossReferenceTests(TestCase):
    def test_each_newsletter_counts_once_by_link_or_clear_name(self):
        newsletter(
            "a@x.com", links=["https://t.co/r/https%3A%2F%2Fgithub.com%2Fk%2FOrca"]
        )
        newsletter("a@x.com", "Again: https://github.com/k/orca.")
        newsletter("b@x.com", "VoiceStudio is out, and k/orca shipped.")
        newsletter("c@x.com", "An orca swam past while we wrote plugins.")
        newsletter("old@x.com", "VoiceStudio", day=date(2026, 12, 1))
        newsletter("d@x.com", links=["https://www.basalt.dev/blog/new"])
        orca, voice = repo("k/orca"), repo("dev/VoiceStudio")
        plugins = repo("openai/plugins", homepage="https://openai.com")
        basalt = repo("jes/basalt", homepage="https://basalt.dev")
        letters = stars.load_newsletters(FIRST, LAST)
        stars.match_newsletters([orca, voice, plugins, basalt], letters)
        self.assertEqual(orca.newsletter_mentions, 2)
        self.assertEqual(voice.newsletter_mentions, 1)
        self.assertEqual(plugins.newsletter_mentions, 0)
        self.assertEqual(basalt.newsletter_mentions, 1)

    def test_discussion_title_can_name_a_project_linked_elsewhere(self):
        post = Resource.objects.create(
            url="https://blog.example.com/voice", title="Post", category="agents"
        )
        Evidence.objects.create(
            resource=post,
            source="hn",
            source_id="7",
            thread_id="7",
            discussion_url="https://news.ycombinator.com/item?id=7",
            title="VoiceStudio clones voices offline",
            points=88,
            published_at=datetime(2026, 12, 21, tzinfo=dt_timezone.utc),
        )
        voice, other = repo("dev/VoiceStudio"), repo("dev/offline")
        start = datetime(2026, 12, 18, tzinfo=dt_timezone.utc)
        end = datetime(2026, 12, 24, 23, tzinfo=dt_timezone.utc)
        stars.match_discussion_titles([voice, other], start, end)
        self.assertEqual(voice.hackerstack_discussions[0]["points"], 88)
        self.assertEqual(other.hackerstack_discussions, [])

    def test_each_database_raises_the_score_by_half(self):
        item = repo("k/orca", stars_gained=1000)
        self.assertEqual(stars.rank_score(item), 1000)
        item.newsletter_mentions = 4
        self.assertEqual(stars.rank_score(item), 1500)
        item.hackerstack_discussions = [{"in_window": True}]
        self.assertEqual(stars.rank_score(item), 2000)

    def test_gather_adds_projects_search_missed_and_requires_star_data(self):
        newsletter("a@x.com", "See https://github.com/found/in-newsletter today")
        found = repo("found/in-newsletter")
        kwargs = dict(ref_date=LAST, since_days=7, token=None, budget=None, warnings=[])
        with (
            patch.object(stars, "fetch_trending", return_value={"top/trend": 900}),
            patch.object(stars, "fetch_repositories", return_value=[found]) as fetch,
            patch.object(stars, "measure_star_gains", return_value=2),
        ):
            pool, sources = stars.gather([repo("known/project")], **kwargs)
        self.assertEqual(
            list(fetch.call_args.args[0]), ["top/trend", "found/in-newsletter"]
        )
        self.assertEqual(found.newsletter_mentions, 1)
        self.assertEqual(len(pool), 2)
        self.assertEqual(sources["newsletters"], 1)
        with (
            patch.object(stars, "fetch_trending", return_value={}),
            patch.object(stars, "fetch_repositories", return_value=[]),
            patch.object(stars, "measure_star_gains", return_value=0),
            self.assertRaises(GitHubRoundupError),
        ):
            stars.gather([repo("known/project")], **kwargs)
