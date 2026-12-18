import json
from datetime import date
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from django.apps import apps
from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase, override_settings
from django.urls import reverse

from blog.github_roundup import (
    RELEASE_BODY_MAX_CHARS,
    RepoCandidate,
    _build_github_synthesis_messages,
    _normalize_release_record,
    build_search_queries,
    filter_recently_featured,
    format_window_range,
    score_repository_signals,
    select_repos_with_runner_ups,
    run_github_roundup_pipeline,
    verify_github_roundup_edition,
)
from blog.intake import IntakeError, submit_digest, publish_digest, unpublish_digest
from blog.models import Digest, GitHubMention, Series
from blog.search import search_content
from blog.testing import TEST_STORAGES
from publishing.revisions import review
from research.github_editorial import SLOTS, order_for_enrichment
from research.github_trending import TRENDING, stage_edited_issue, submit_trending
from research.models import ResearchRun
from rohans_weblog.jev import JEV_MODEL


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
class TrendingContinuationTests(TestCase):
    def setUp(self):
        self.series = Series.objects.create(
            slug=TRENDING, name="Github Trending", auto_publish=True
        )
        self.day = date(2026, 12, 17)
        self.edition = Digest.objects.create(
            series=self.series,
            digest_date=self.day,
            external_id="smuse-issue-ten",
            title="GitHub AI Trending — Edition 10 (Dec 17, 2026)",
            body_md="https://github.com/known-org/known\n\n**Filtered out:** https://github.com/skipped-org/skipped",
        )
        publish_digest(self.edition)
        self.edition.refresh_from_db()
        self.bundle = json.loads(
            (
                Path(__file__).resolve().parents[1]
                / "research/editions/github-trending-2026-12-17.json"
            ).read_text(encoding="utf-8")
        )

    def test_original_edition_and_feed_stay_live_until_review(self):
        old = self.edition
        result = stage_edited_issue(self.bundle)
        self.assertEqual(result["state"], "pending")
        self.assertEqual(result["url"], "/digests/github-trending/2026-12-17/")
        current = self.series.digests.get()
        self.assertEqual(current.body_md, old.body_md)
        self.assertEqual(current.mirrored_feed_item.body, old.mirrored_feed_item.body)
        self.assertEqual(
            current.revisions.get(state="approved").snapshot["body_md"], old.body_md
        )
        check = verify_github_roundup_edition(self.day)
        self.assertEqual(
            (check["edition_number"], check["revision_state"]), (10, "pending")
        )
        with self.assertRaisesMessage(IntakeError, "editor's revision"):
            submit_trending(day=self.day, number=10)
        editor = get_user_model().objects.create_superuser(username="editor")
        review(current.revisions.get(pk=result["revision_id"]), editor, approve=True)
        current.refresh_from_db()
        self.assertEqual(current.external_id, old.external_id)
        self.assertEqual(current.published_at, old.published_at)
        self.assertEqual(current.mirrored_feed_item_id, old.mirrored_feed_item_id)
        self.assertIn("DeskDive", current.mirrored_feed_item.body)
        page = self.client.get(result["url"])
        self.assertContains(page, "Edition No. 10")
        self.assertContains(page, "Adopt / skip", count=2)
        self.assertNotContains(page, "0 stars at review")
        self.assertContains(page, "/digests/github-trending/projects/")
        self.assertContains(
            self.client.get("/digests/github-trending/topics/agents/"), "freefall"
        )

    def test_retire_weekly_preserves_records_and_hides_feeds_and_search(self):
        weekly = Series.objects.create(
            slug="github-weekly", name="GitHub Weekly", auto_publish=True
        )
        issue, _ = submit_digest(
            series=weekly,
            title="ObsoleteWeeklyTitle",
            digest_date="2026-12-08",
            body="Superseded coverage.",
        )
        card = issue.mirrored_feed_item
        self.assertContains(self.client.get("/"), "ObsoleteWeeklyTitle")
        migration = import_module("blog.migrations.0015_retire_github_weekly")
        migration.retire(apps, SimpleNamespace(connection=connection))
        weekly.refresh_from_db()
        self.assertFalse(weekly.is_active)
        self.assertEqual(weekly.digests.get().mirrored_feed_item_id, card.pk)
        self.assertEqual(self.client.get(card.get_absolute_url()).status_code, 404)
        self.assertNotContains(self.client.get("/"), "ObsoleteWeeklyTitle")
        self.assertFalse(search_content("ObsoleteWeeklyTitle")["feed_items"].exists())
        self.assertNotContains(self.client.get("/digests/"), weekly.get_absolute_url())
        for old_url in [weekly.get_absolute_url(), issue.get_absolute_url()]:
            self.assertRedirects(
                self.client.get(old_url),
                self.series.get_absolute_url(),
                status_code=301,
            )
        self.assertRedirects(
            self.client.get("/digests/github-weekly/projects/?q=abc"),
            "/digests/github-trending/projects/?q=abc",
            status_code=301,
        )
        self.assertRedirects(
            self.client.get("/digests/github-weekly/topics/agents/"),
            "/digests/github-trending/topics/",
            status_code=301,
        )
        self.assertEqual(
            self.client.get(self.edition.get_absolute_url()).status_code, 200
        )
        with self.assertRaises(IntakeError):
            submit_digest(
                series=weekly,
                title="No more",
                digest_date="2026-12-18",
                body="No more issues.",
            )

    def test_following_thursday_uses_archive_number_and_only_eligible_ai(self):
        pool = [
            candidate("known", "llm"),
            candidate("skipped", "llm"),
            candidate("storage", "database", 9000),
        ]
        for repo in pool:
            repo.created_at = "2026-12-20T00:00:00Z"
            repo.pushed_at = "2026-12-21T00:00:00Z"
        next_day = date(2026, 12, 24)
        with (
            patch(
                "blog.github_roundup.discover_repositories", return_value=pool
            ) as discover,
            patch("blog.github_roundup.enrich_repositories"),
        ):
            result = run_github_roundup_pipeline(
                digest_date=next_day,
                use_jev=False,
                use_llm=False,
                use_watchlist=False,
            )
        self.assertEqual(result["status"], "submitted")
        queries = discover.call_args.kwargs["queries"]
        self.assertTrue(all("is:public" in q and q.count(" OR ") <= 5 for q in queries))
        self.assertTrue(any("llm" in q and "stars:0..99" in q for q in queries))
        self.assertTrue(any("pushed:2026-12-18..2026-12-24" in q for q in queries))
        self.assertEqual(
            [r["full_name"] for r in result["selected_repos"]], ["skipped-org/skipped"]
        )
        self.assertEqual(result["memory_skipped"], 1)
        self.assertEqual(result["revision_state"], "pending")
        self.assertEqual(result["digest_status"], "draft")
        self.assertFalse(Series.objects.filter(slug="github-weekly").exists())
        check = verify_github_roundup_edition(next_day)
        self.assertEqual(check["edition_number"], 11)
        self.assertIn("Edition 11 (Dec 24, 2026)", check["title"])

    def test_ambiguous_or_misnumbered_archive_stops_staging(self):
        with self.assertRaisesMessage(IntakeError, "Edition number"):
            stage_edited_issue({**self.bundle, "edition_number": 11})
        Digest.objects.create(
            series=self.series,
            digest_date=self.day,
            external_id="duplicate",
            title="Duplicate",
        )
        with self.assertRaisesMessage(IntakeError, "Multiple Trending"):
            stage_edited_issue(self.bundle)
        self.assertFalse(self.edition.revisions.exists())


@override_settings(STORAGES=TEST_STORAGES)
class WeeklyEditorialTests(TestCase):
    def test_window_includes_seven_complete_utc_dates(self):
        previous, first, last, tomorrow = [candidate(str(i)) for i in range(4)]
        previous.created_at = "2026-12-03T23:59:59Z"
        first.created_at = "2026-12-04T00:00:00Z"
        last.created_at = "2026-12-10T23:59:59.999999Z"
        tomorrow.created_at = "2026-12-11T00:00:00Z"
        pool = [previous, first, last, tomorrow]
        score_repository_signals(pool, ref_date=DAY)
        self.assertEqual([r.weekly_event for r in pool], ["", "Launch", "Launch", ""])
        self.assertEqual(format_window_range(DAY, 1), "Dec 10, 2026")
        messages = _build_github_synthesis_messages([first, last], DAY)
        inputs = json.loads(messages[1]["content"])
        self.assertEqual(inputs["window_start"], "2026-12-04")
        self.assertEqual(inputs["window_label"], "Dec 4–10, 2026")

    def test_upgrade_details_reach_both_models_and_jev_version_is_recorded(self):
        repo = release(candidate(topic="llm"))
        migration = "Upgrade tip — disable `auto_discovery` on older devices."
        repo.latest_release_body = _normalize_release_record(
            {
                "tag_name": repo.latest_release_tag,
                "body": "New capability. " * 90 + "\n" + migration,
            }
        )["body"]
        self.assertLessEqual(len(repo.latest_release_body), RELEASE_BODY_MAX_CHARS)
        self.assertTrue(repo.latest_release_body.endswith(migration))
        with (
            patch.dict("os.environ", {"JEV_API_KEY": "fake"}),
            patch("blog.github_roundup.discover_repositories", return_value=[repo]),
            patch("blog.github_roundup.enrich_repositories"),
            patch(
                "blog.github_roundup._http_post_json_with_backoff",
                return_value={
                    "answers": {
                        "signal": {"noul": 0.91},
                        "novelty": {"noul": 0.4},
                        "section": {"choice": "hardware"},
                        "depth": {"choice": "feature"},
                    }
                },
            ) as post,
        ):
            result = run_github_roundup_pipeline(
                digest_date=DAY, use_llm=False, use_watchlist=False
            )

        sent = post.call_args.args[1]
        self.assertEqual(sent["model"], JEV_MODEL)
        self.assertEqual(sent["state"]["release_notes"], repo.latest_release_body)
        messages = _build_github_synthesis_messages([repo], DAY)
        inputs = json.loads(messages[1]["content"])
        evidence = inputs["dossier"][0]["repositories"][0]
        self.assertEqual(evidence["release_notes"], repo.latest_release_body)
        finding = ResearchRun.objects.get(pk=result["run_id"]).findings.get()
        self.assertEqual(finding.evidence["jev_model"], JEV_MODEL)
        self.assertEqual(finding.evidence["novelty"], 0.4)
        self.assertEqual(result["jev_model"], JEV_MODEL)
        self.assertIn("v2.0.0", result["edition_headline"])
        card = result["normalized_payload"]["top_stories"][0]
        self.assertIn("New capability", card["blurb"])
        self.assertLessEqual(len(card["blurb"]), 160)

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
        item.latest_release_tag = "v0.1.0"
        item.latest_release_published_at = "2022-02-01T00:00:00Z"
        item.latest_release_body = "Outdated announcement."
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
        messages = _build_github_synthesis_messages([item], DAY)
        self.assertNotIn("Outdated announcement", messages[1]["content"])
        self.assertNotIn("v0.1.0", messages[1]["content"])
        item.hackerstack_discussions[0]["in_window"] = False
        score_repository_signals([item], ref_date=DAY)
        self.assertEqual(item.exclusion_reason, "no_weekly_event")

    def test_enrichment_ties_preserve_discovery_order_within_each_pool(self):
        first = candidate("zulu", stars=300)
        later = candidate("alpha", stars=300)
        small = candidate("yankee")
        other_small = candidate("bravo")
        strongest = release(candidate("victor", stars=300))
        pool = [first, later, small, other_small, strongest]
        score_repository_signals(pool, ref_date=DAY)
        self.assertEqual(
            order_for_enrichment(pool), [small, strongest, other_small, first, later]
        )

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
            slug=TRENDING, name="GitHub AI Trending", auto_publish=True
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
        for repo in pool:
            repo.topics.append("llm")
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
        self.assertEqual(issue.status, Digest.STATUS_DRAFT)
        publish_digest(issue)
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
            release(candidate("first", "llm", stars=200)),
            release(candidate("second", "llm", stars=300)),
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
        self.series = Series.objects.create(slug=TRENDING, name="GitHub AI Trending")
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
