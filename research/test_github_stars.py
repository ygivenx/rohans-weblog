import base64
import io
import json
import os
from datetime import date, datetime, timedelta, timezone as dt_timezone
from http.client import IncompleteRead
from unittest.mock import patch
from urllib.error import HTTPError

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from blog.github_roundup import (
    GitHubApiBudget,
    GitHubRoundupError,
    RepoCandidate,
    score_repository_signals,
)
from blog.models import Digest, FeedItem, NewsletterEmail, Series, Subscriber
from hackerstack.models import Evidence, Resource
from blog.testing import TEST_STORAGES
from research import github_stars as stars
from research.github_trending import submit_trending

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

    def test_trending_gain_stands_in_for_a_failed_lookup(self):
        def down(request, timeout):
            raise HTTPError(request.full_url, 422, "no", {}, io.BytesIO(b""))

        shown, hidden = repo("acme/shown"), repo("acme/hidden")
        self.measure([shown, hidden], down, fallback={"acme/shown": 900})
        self.assertEqual(shown.stars_gained, 900)
        self.assertIsNone(hidden.stars_gained)
        # Without one, an edition of only this week's launches must not go out.
        with self.assertRaises(GitHubRoundupError):
            self.measure([repo("acme/shown"), repo("acme/hidden")], down)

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


@override_settings(STORAGES=TEST_STORAGES)
class ScheduledRunTests(TestCase):
    """The Thursday command, with only the network replaced."""

    def setUp(self):
        self.today = timezone.now().astimezone(dt_timezone.utc).date()
        self.broken = set()
        self.calls = {}
        self.sleeps = []
        Series.objects.update_or_create(
            slug="github-trending",
            defaults={
                "name": "GitHub AI Trending",
                "is_active": True,
                "auto_publish": True,
            },
        )

    def item(self, slug):
        owner, name = slug.split("/")
        return {
            "full_name": slug,
            "name": name,
            "owner": {"login": owner},
            "html_url": f"https://github.com/{slug}",
            "description": "Local LLM agent runtime with MCP tools",
            "stargazers_count": 20000,
            "forks_count": 900,
            "language": "Python",
            "license": {"spdx_id": "MIT"},
            "topics": ["llm", "agent"],
            "created_at": "2025-01-01T00:00:00Z",
            "pushed_at": f"{self.today}T01:00:00Z",
        }

    def respond(self, request, timeout=None):
        url = request.full_url
        count = self.calls[url] = self.calls.get(url, 0) + 1
        if "github.com/trending" in url:
            return io.BytesIO(
                b'<article><h2><a href="/trend0/agent-kit">x</a></h2>'
                b"5,000 stars this week</article>"
            )
        if "/search/repositories" in url:
            items = [self.item(f"owner{i}/agent-tool-{i}") for i in range(14)]
            return io.BytesIO(json.dumps({"items": items}).encode())
        slug, _, rest = url.split("/repos/", 1)[1].partition("/")
        name, _, rest = rest.partition("/")
        kind = rest.split("?")[0]
        if kind in self.broken:
            raise HTTPError(
                url,
                403,
                "Forbidden",
                {"X-RateLimit-Remaining": "0"},
                io.BytesIO(b"API rate limit exceeded"),
            )
        if count == 1 and slug == "owner1":
            raise ConnectionResetError("dropped")
        if count == 1 and slug == "owner2":
            raise IncompleteRead(b"")
        if count == 1 and slug == "owner3":
            raise HTTPError(
                url,
                403,
                "Forbidden",
                {"X-RateLimit-Remaining": "4000", "Retry-After": "30"},
                io.BytesIO(b"You have exceeded a secondary rate limit"),
            )
        if kind == "stargazers/history":
            sunday = self.today - timedelta(days=(self.today.weekday() + 1) % 7)
            stars_a_day = 700 if slug == "trend0" else 100 + int(slug[5:])
            weeks = [
                week(sunday - timedelta(weeks=n), [stars_a_day] * 7) for n in range(2)
            ]
            return io.BytesIO(json.dumps(weeks).encode())
        if kind == "readme":
            text = (
                f"# {name}\n\nA local LLM agent runtime with MCP tools for {slug}.\n\n"
                "## Installation\n```bash\npip install agent-kit\n```\n\n"
                + "It runs tools, keeps traces and replays failed agent steps. " * 12
            )
            body = {
                "encoding": "base64",
                "content": base64.b64encode(text.encode()).decode(),
            }
            return io.BytesIO(json.dumps(body).encode())
        if kind == "contents":
            files = ["pyproject.toml", "src", "tests", "README.md", "LICENSE"]
            return io.BytesIO(json.dumps([{"name": f} for f in files]).encode())
        if kind == "releases":
            return io.BytesIO(b"[]")
        return io.BytesIO(json.dumps(self.item(f"{slug}/{name}")).encode())

    def run_job(self, *args):
        out = io.StringIO()
        env = {"GITHUB_TOKEN": "test", "JEV_API_KEY": "", "OPENAI_API_KEY": ""}
        with (
            patch.dict(os.environ, env),
            patch("blog.github_roundup.urlopen", side_effect=self.respond),
            patch("research.github_stars.urlopen", side_effect=self.respond),
            patch("blog.github_roundup.time.sleep", side_effect=self.sleeps.append),
        ):
            call_command(
                "generate_github_roundup",
                "--require-edition",
                "--require-token",
                *args,
                stdout=out,
            )
        return out.getvalue()

    def test_dropped_connections_and_burst_limits_do_not_stop_the_edition(self):
        newsletter(
            "a@x.com", "See https://github.com/owner0/agent-tool-0", day=self.today
        )
        output = self.run_job()
        self.assertIn("status=published", output)
        digest = Digest.objects.get(digest_date=self.today)
        self.assertEqual(digest.status, Digest.STATUS_PUBLISHED)
        ranked = list(
            digest.github_mentions.order_by("pk").values_list("repository", flat=True)
        )
        self.assertEqual(len(ranked), 10)
        self.assertIn("trend0/agent-kit", ranked)
        # 700 stars and a newsletter outrank 707 to 791 without one.
        self.assertIn("owner0/agent-tool-0", ranked)
        self.assertNotIn("owner1/agent-tool-1", ranked)
        self.assertTrue(any(30 <= pause <= 32 for pause in self.sleeps))

    def test_request_limit_fails_the_job_instead_of_publishing_a_short_edition(self):
        self.broken = {"contents"}
        with self.assertRaises(CommandError):
            self.run_job()
        self.assertFalse(Digest.objects.exists())

        self.broken = set()
        self.assertIn("status=published", self.run_job())

    def test_rerun_replaces_a_live_issue_and_the_old_one_can_be_restored(self):
        day = self.today - timedelta(days=1)
        old, _ = submit_trending(
            day=day,
            number=1,
            edition_headline="Old picks",
            sections=[
                {
                    "heading": "Projects",
                    "items": [
                        {
                            "title": "old/pick",
                            "summary": "An older pick.",
                            "url": "https://github.com/old/pick",
                        }
                    ],
                }
            ],
        )
        self.assertEqual(old.status, Digest.STATUS_PUBLISHED)
        # An edit made in the admin after publication must survive too.
        old.title = "Edited by hand"
        old.save()
        url, published_at = old.get_absolute_url(), old.published_at

        subscriber = Subscriber.objects.create(email="reader@example.com")
        with self.settings(DIGEST_EMAILS_ENABLED=True):
            output = self.run_job("--date", day.isoformat())
        self.assertIn("updated", output)
        new = Digest.objects.get()
        self.assertEqual(
            (new.pk, new.get_absolute_url(), new.published_at),
            (old.pk, url, published_at),
        )
        self.assertEqual(new.payload_json["edition_number"], 1)
        self.assertEqual(new.github_mentions.count(), 10)
        self.assertFalse(new.github_mentions.filter(repository="old/pick").exists())
        self.assertEqual(FeedItem.objects.count(), 1)
        self.assertFalse(subscriber.deliveries.exists())

        self.client.force_login(
            get_user_model().objects.create_superuser(username="editor")
        )
        saved = new.revisions.get(snapshot__title="Edited by hand")
        self.client.post(
            reverse("admin:publishing_digestrevision_changelist"),
            {"action": "restore_revision", "_selected_action": [saved.pk]},
        )
        new.refresh_from_db()
        self.assertEqual(new.title, "Edited by hand")
        self.assertEqual(new.get_absolute_url(), url)
        self.assertEqual(
            list(new.github_mentions.values_list("repository", flat=True)), ["old/pick"]
        )
        # The replacement stays available as well.
        self.assertEqual(new.revisions.filter(state="approved").count(), 4)
        self.assertEqual(FeedItem.objects.count(), 1)

    def test_newsletter_gap_is_filled_without_touching_the_morning_digest(self):
        mail = {
            "id": "<gap@x.com>",
            "date": self.today.isoformat(),
            "sender": "A",
            "sender_email": "a@x.com",
            "subject": "Tools",
            "body": "See https://github.com/owner0/agent-tool-0",
            "links": [],
        }
        with patch(
            "blog.morning_digest.fetch_newsletters_from_gmail",
            return_value={"checked": True, "newsletters": [mail], "skipped_cached": 4},
        ) as fetch:
            out = io.StringIO()
            call_command(
                "sync_newsletters",
                "--cache",
                "--days",
                "7",
                "--limit",
                "300",
                stdout=out,
            )
        self.assertEqual(fetch.call_args.kwargs["since_days"], 7)
        self.assertIn("1 new, 4 already stored", out.getvalue())
        self.assertEqual(NewsletterEmail.objects.count(), 1)
        self.assertFalse(Digest.objects.exists())
