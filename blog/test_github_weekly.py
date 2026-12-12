from datetime import date
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.urls import reverse

from blog.github_roundup import (
    RepoCandidate,
    build_search_queries,
    filter_recently_featured,
    score_repository_signals,
    select_repos_with_runner_ups,
    run_github_roundup_pipeline,
)
from blog.intake import submit_digest, publish_digest, unpublish_digest
from blog.models import Digest, GitHubMention, Series
from blog.testing import TEST_STORAGES
from research.github_editorial import SLOTS, order_for_enrichment


DAY = date(2026, 12, 10)


def candidate(name="tool", topic="database", stars=17):
    full = f"{name}-org/{name}"
    return RepoCandidate(
        full_name=full,
        owner=f"{name}-org",
        name=name,
        html_url=f"https://github.com/{full}",
        description=f"A reproducible {topic} implementation for small teams.",
        topics=[topic],
        language="Rust",
        stars=stars,
        release_fetch_status="not_found",
        enriched=True,
        root_entries=["Cargo.toml", "src", "tests"],
        root_fetch_status="ok",
        readme_excerpt=f"An inspectable {topic} project.",
        readme_fetch_status="ok",
        created_at="2026-12-06T12:00:00Z",
        pushed_at="2026-12-09T01:00:00Z",
    )


def release(repo, version="v2.0.0"):
    repo.latest_release_tag = version
    repo.latest_release_published_at = "2026-12-09T00:00:00Z"
    repo.latest_release_body = "Adds an incremental compilation mode."
    repo.latest_release_url = repo.html_url + "/releases/tag/" + version
    repo.release_fetch_status = "ok"
    return repo


@override_settings(STORAGES=TEST_STORAGES)
class WeeklyEditorialTests(TestCase):
    def test_small_repo_can_lead_and_only_this_week_counts(self):
        old = candidate("old", stars=1000000)
        old.created_at = "2020-01-01T00:00:00Z"
        old.latest_release_tag = "v1"
        old.latest_release_published_at = "2024-01-01T00:00:00Z"
        recent = candidate("large", stars=500000)
        gem = release(candidate("tiny", "compiler", stars=0))
        pool = [old, recent, gem]
        score_repository_signals(pool, ref_date=DAY)
        selected, rest = select_repos_with_runner_ups(pool)
        self.assertEqual(selected, [gem, recent])
        self.assertEqual(rest, [])
        self.assertTrue(gem.is_lead)
        self.assertEqual(gem.section, "languages")
        self.assertEqual(gem.weekly_date, "2026-12-09")
        self.assertEqual(old.exclusion_reason, "no_weekly_event")

    def test_current_discussion_can_surface_older_project(self):
        item = candidate("older", "robotics")
        item.created_at = "2022-01-01T00:00:00Z"
        item.hackerstack_discussions = [
            {
                "source": "Hacker News",
                "date": "2026-12-08",
                "url": "https://news.ycombinator.com/item?id=1",
                "in_window": True,
            }
        ]
        score_repository_signals([item], ref_date=DAY)
        self.assertEqual(item.weekly_event, "Discussion")
        self.assertEqual(item.section, "hardware")
        item.hackerstack_discussions[0]["in_window"] = False
        score_repository_signals([item], ref_date=DAY)
        self.assertEqual(item.exclusion_reason, "no_weekly_event")

    def test_discovery_and_enrichment_keep_small_and_established_candidates(self):
        queries = build_search_queries(DAY)
        self.assertTrue(any("stars:0..99" in q and "created:" in q for q in queries))
        self.assertTrue(any("pushed:" in q and "created:" not in q for q in queries))
        self.assertFalse(
            any("..99 " in q for q in build_search_queries(DAY, min_stars=100))
        )
        big = [candidate(f"big{i}", stars=500 + i) for i in range(20)]
        small = candidate("small")
        established = candidate("existing", stars=200)
        established.enriched = False
        established.created_at = "2010-01-01T00:00:00Z"
        pool = big + [small, established]
        score_repository_signals(pool, ref_date=DAY)
        first = order_for_enrichment(pool)[:5]
        self.assertIn(small, first)
        self.assertIn(established, first)

    def test_full_issue_roles_visual_and_radar(self):
        series = Series.objects.create(
            slug="github-weekly", name="GitHub Weekly", auto_publish=True
        )
        returning = release(candidate("returning", stars=1700))
        prior, _ = submit_digest(
            series=series,
            title="Previous year",
            digest_date="2025-03-01",
            sections=[
                {
                    "heading": "Tooling",
                    "items": [
                        {
                            "title": returning.full_name,
                            "url": returning.html_url,
                            "summary": "Original coverage.",
                        }
                    ],
                }
            ],
        )
        pool = [release(candidate("lead", "debugger", 900)), returning]
        pool.extend(
            candidate(f"gem{i}", topic)
            for i, topic in enumerate(["numerical", "embedded", "database"])
        )
        pool.extend(candidate(f"large{i}", "networking", 1000) for i in range(10))
        pool[5].readme_dossier = {
            "architecture": "A local queue routes events to workers."
        }
        with (
            patch("blog.github_roundup.discover_repositories", return_value=pool),
            patch("blog.github_roundup.enrich_repositories"),
        ):
            result = run_github_roundup_pipeline(
                digest_date=DAY, use_jev=False, use_llm=False, use_watchlist=False
            )
        issue = Digest.objects.get(pk=result["digest_id"])
        sections = issue.payload_json["sections"]
        self.assertEqual([s["heading"] for s in sections], list(SLOTS))
        self.assertEqual(len(sections[2]["items"]), 3)
        self.assertEqual(len(sections[3]["items"]), 1)
        self.assertEqual(len(issue.payload_json["also_in_inbox"]), 2)
        self.assertEqual(issue.github_mentions.count(), 10)
        self.assertEqual(len({r["full_name"] for r in result["selected_repos"]}), 10)
        page = self.client.get(issue.get_absolute_url())
        self.assertContains(page, "Why this week", count=10)
        self.assertContains(page, "On My Radar")
        self.assertContains(page, "Previously covered")
        self.assertContains(page, prior.get_absolute_url() + "#")
        self.assertNotContains(page, "Average Stars/Day")
        self.assertNotContains(page, "AI Engineering Infrastructure")

    def test_timeline_uses_observed_dates(self):
        pool = [
            release(candidate("first", stars=200)),
            release(candidate("second", stars=300)),
        ]
        with (
            patch("blog.github_roundup.discover_repositories", return_value=pool),
            patch("blog.github_roundup.enrich_repositories"),
        ):
            result = run_github_roundup_pipeline(
                digest_date=DAY,
                use_jev=False,
                use_llm=False,
                use_watchlist=False,
                dry_run=True,
            )
        story = result["normalized_payload"]["sections"][1]["items"][0]
        visual = story["explainer"]
        self.assertEqual(visual["kind"], "timeline")
        self.assertIn("2026-12-06", visual["rows"][0]["label"])
        self.assertIn("2026-12-09", visual["rows"][1]["label"])
        self.assertFalse(GitHubMention.objects.exists())


@override_settings(STORAGES=TEST_STORAGES)
class WeeklyArchiveTests(TestCase):
    def setUp(self):
        self.series = Series.objects.create(slug="github-weekly", name="GitHub Weekly")
        self.project = reverse("blog:github_project", args=["team", "db.engine"])
        self.topic = reverse("blog:github_topic", args=["databases"])

    def edition(self, day, label):
        digest, _ = submit_digest(
            series=self.series,
            title=label,
            digest_date=day,
            sections=[
                {
                    "heading": "Hidden Gems",
                    "items": [
                        {
                            "title": "Team/DB.Engine",
                            "url": "https://github.com/Team/DB.Engine",
                            "summary": label,
                            "repo_meta": {
                                "topic": "databases",
                                "full_name": "Team/DB.Engine",
                                "what_changed": label,
                                "release_tag": "v1.0.0",
                            },
                        }
                    ],
                }
            ],
        )
        return digest

    def test_history_and_topics_include_only_published_current_revision(self):
        first = self.edition("2024-10-01", "First discovery")
        self.assertEqual(self.client.get(self.project).status_code, 404)
        publish_digest(first)
        second = self.edition("2026-11-01", "Second discovery")
        publish_digest(second)
        proposed = self.edition("2026-11-01", "Private revision")
        self.assertEqual(proposed.submitted_revision.state, "pending")
        html = self.client.get(self.project)
        self.assertContains(html, first.get_absolute_url() + "#")
        self.assertContains(html, second.get_absolute_url() + "#")
        self.assertNotContains(html, "Private revision")
        self.assertContains(html, self.topic)
        self.assertContains(self.client.get(self.topic), self.project)
        self.assertContains(self.client.get(reverse("blog:github_topics")), self.topic)
        directory = reverse("blog:github_projects")
        self.assertContains(self.client.get(directory, {"q": "TEAM"}), "2 appearances")
        self.assertNotContains(
            self.client.get(directory, {"q": "missing"}), self.project
        )
        self.assertContains(
            self.client.get(second.get_absolute_url()), first.get_absolute_url() + "#"
        )
        unpublish_digest(second)
        self.assertNotContains(self.client.get(self.project), "Second discovery")
        unpublish_digest(first)
        self.assertEqual(self.client.get(self.project).status_code, 404)
        self.assertEqual(self.client.get(self.topic).status_code, 404)

    def test_no_recycled_coverage_after_21_days_or_quiet_patch(self):
        old = self.edition("2024-01-01", "Original")
        item = candidate()
        item.full_name = "team/db.engine"
        self.assertEqual(filter_recently_featured([item], ref_date=DAY)[1], 0)
        publish_digest(old)
        self.assertEqual(filter_recently_featured([item], ref_date=DAY)[1], 1)
        release(item, "v1.0.1")
        self.assertEqual(filter_recently_featured([item], ref_date=DAY)[1], 1)
        release(item, "v2.0.0")
        self.assertEqual(filter_recently_featured([item], ref_date=DAY)[1], 0)
        self.assertTrue(item.major_release_return)
