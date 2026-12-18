from datetime import date
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from blog.intake import IntakeError, publish_digest, submit_digest
from blog.models import Digest, FeedItem, Series
from blog.testing import TEST_STORAGES
from research.models import ResearchRun, ResearchSource
from research.pipelines.medical import collect_sources, stage_medical
from rohans_weblog.jev import JEV_MODEL
from .explainers import validate_spec
from .models import DigestRevision, VisualExplainer
from .revisions import review


@override_settings(STORAGES=TEST_STORAGES)
class MedicalReviewTests(TestCase):
    def setUp(self):
        self.editor = get_user_model().objects.create_superuser(username="editor")
        self.client.force_login(self.editor)
        self.bundle = {
            "date": "2026-03-03",
            "title": "Edition one",
            "stories": [
                {
                    "id": "12345",
                    "title": "A sample study",
                    "summary": "Example research summary for a review.",
                    "explainer": {
                        "kind": "process",
                        "title": "Study design",
                        "rows": [
                            {"label": "First step", "detail": "Example step one."},
                            {"label": "Next step", "detail": "Example step two."},
                        ],
                    },
                }
            ],
        }
        with patch(
            "research.collectors.medical._get",
            return_value={
                "result": {
                    "12345": {
                        "uid": "12345",
                        "title": "Test article",
                        "fulljournalname": "Test journal",
                    }
                }
            },
        ):
            self.sources = collect_sources(identifiers=["12345", "12345"])["run_id"]

    def submit(self):
        result = stage_medical(replay=self.sources, bundle=self.bundle)
        return DigestRevision.objects.get(pk=result["revision_id"])

    def test_reader_suggestions_send_only_public_title_and_never_select_or_publish(
        self,
    ):
        row = {
            "kind": "pubmed",
            "identifier": "12345",
            "title": "AI scribe workload",
            "url": "https://pubmed.ncbi.nlm.nih.gov/12345/",
            "evidence": {"journal": "Test journal"},
        }
        with (
            patch.dict("os.environ", {"JEV_API_KEY": "test"}),
            patch("research.pipelines.medical.collect", return_value=[row]),
            patch(
                "research.pipelines.medical._http_post_json_with_backoff",
                return_value={
                    "answers": {
                        "reader": {"choice": "clinician"},
                        "decision": {"choice": "time"},
                    }
                },
            ) as api,
        ):
            result = collect_sources(identifiers=["12345"], use_jev=True)
        sent = api.call_args.args[1]
        self.assertEqual(sent["state"], {"public_study_title": row["title"]})
        self.assertEqual(sent["model"], JEV_MODEL)
        finding = ResearchRun.objects.get(pk=result["run_id"]).findings.get()
        self.assertEqual(
            finding.evidence["reading_suggestion"],
            {"reader": "clinician", "decision": "time", "jev_model": JEV_MODEL},
        )
        self.assertFalse(Digest.objects.exists())

    def test_bad_reading_suggestion_preserves_citation(self):
        row = {
            "kind": "pubmed",
            "identifier": "12345",
            "title": "AI and care",
            "url": "https://pubmed.ncbi.nlm.nih.gov/12345/",
            "evidence": {},
        }
        with (
            patch.dict("os.environ", {"JEV_API_KEY": "test"}),
            patch("research.pipelines.medical.collect", return_value=[row]),
            patch(
                "research.pipelines.medical._http_post_json_with_backoff",
                return_value={"answers": {"reader": {"choice": "other"}}},
            ),
        ):
            result = collect_sources(identifiers=["12345"], use_jev=True)
        self.assertTrue(result["warnings"])
        self.assertEqual(result["sources"], [{"id": "12345", "title": "AI and care"}])
        self.assertEqual(
            ResearchRun.objects.get(pk=result["run_id"]).findings.count(), 1
        )

    def test_healthcare_edition_context_is_supplemental_to_the_primary_study(self):
        self.bundle.update(lede="Follow the work.", through_line="Measure review time.")
        story = self.bundle["stories"][0]
        story.update(
            heading="The inbox",
            kicker="Study design",
            action="Check the review time.",
            reading=[
                {
                    "name": "Example",
                    "url": "https://example.org/reading?utm_source=test",
                }
            ],
        )
        rev = self.submit()
        self.assertEqual(rev.digest.series.name, "AI in Healthcare")
        payload = rev.snapshot["payload_json"]
        self.assertEqual(payload["edition_number"], 1)
        self.assertEqual(payload["lede"], self.bundle["lede"])
        section = payload["sections"][0]
        self.assertEqual(section["heading"], "The inbox")
        item = section["items"][0]
        self.assertEqual(item["why_it_matters"], story["action"])
        self.assertEqual(item["sources"][0]["url"], item["url"])
        self.assertEqual(item["sources"][1]["url"], "https://example.org/reading")
        review(rev, self.editor, approve=True)
        self.bundle["date"] = "2026-03-10"
        self.assertEqual(self.submit().snapshot["payload_json"]["edition_number"], 2)
        story["reading"][0]["url"] = "https://mail.google.com/mail/u/0/"
        with self.assertRaisesMessage(ValueError, "public reading link"):
            self.submit()

    def test_review_preview_and_replacement(self):
        rev = self.submit()
        digest = rev.digest
        url = digest.get_absolute_url()
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertFalse(FeedItem.objects.exists())
        self.assertEqual(VisualExplainer.objects.count(), 1)
        self.assertEqual(rev.run.findings.get().evidence["journal"], "Test journal")
        preview = reverse("admin:publishing_digestrevision_preview", args=[rev.pk])
        self.client.logout()
        self.assertEqual(self.client.get(preview).status_code, 302)
        self.client.force_login(self.editor)
        page = self.client.get(preview)
        self.assertContains(page, "Private preview")
        self.assertContains(page, "First step")
        self.assertContains(page, "PMID 12345")
        self.assertContains(
            self.client.get(
                reverse("admin:publishing_digestrevision_change", args=[rev.pk])
            ),
            "Preview revision",
        )
        self.client.post(
            reverse("admin:publishing_digestrevision_changelist"),
            {"action": "approve_revision", "_selected_action": [rev.pk]},
        )
        rev.refresh_from_db()
        self.assertEqual(rev.reviewer, self.editor)
        self.assertContains(self.client.get(url), "Explain visually")
        self.assertContains(self.client.get(url), "Example step two.")
        card = FeedItem.objects.get()
        self.bundle["title"] = "Updated edition"
        self.bundle["stories"][0]["title"] = "Revised finding"
        replacement = self.submit()
        self.assertNotContains(self.client.get(url), "Revised finding")
        self.assertNotIn("Updated edition", FeedItem.objects.get().title)
        review(replacement, self.editor, approve=True)
        self.assertContains(self.client.get(url), "Revised finding")
        self.assertEqual(FeedItem.objects.get().pk, card.pk)
        self.assertIn("Updated edition", FeedItem.objects.get().title)
        self.assertEqual(ResearchSource.objects.count(), 1)
        self.assertEqual(rev.snapshot["title"], "Edition one")

    def test_no_direct_publish_and_no_stale_approval(self):
        Series.objects.create(
            slug="medical-weekly", name="Medical Weekly", auto_publish=True
        )
        first = self.submit()
        second = self.submit()
        with self.assertRaises(ValueError):
            review(first, self.editor, approve=True)
        with self.assertRaises(ValueError):
            publish_digest(second.digest)
        with self.assertRaises(IntakeError):
            submit_digest(
                series="medical-weekly",
                title="Bypass",
                digest_date="2026-03-03",
                body="Free text",
            )
        self.client.post(
            reverse("admin:blog_digest_changelist"),
            {"action": "publish_selected", "_selected_action": [first.digest_id]},
        )
        review(second, self.editor, approve=False)
        with self.assertRaises(ValueError):
            review(second, self.editor, approve=True)
        self.assertEqual(Digest.objects.get().status, "draft")
        self.assertFalse(FeedItem.objects.exists())

    def test_failed_or_untrusted_input_cannot_replace_a_draft(self):
        rev = self.submit()
        self.bundle["stories"][0]["id"] = "99999"
        with self.assertRaises(ValueError):
            self.submit()
        self.assertEqual(ResearchRun.objects.first().status, "failed")
        rev.refresh_from_db()
        self.assertEqual(rev.state, "pending")
        outsider = get_user_model().objects.create_user("outsider", is_staff=True)
        with self.assertRaises(PermissionError):
            review(rev, outsider, approve=True)
        rev.run.findings.update(url="https://example.org/")
        with self.assertRaises(ValueError):
            review(rev, self.editor, approve=True)
        self.assertFalse(FeedItem.objects.exists())

    def test_dry_run_never_creates_an_edition(self):
        output = stage_medical(replay=self.sources, bundle=self.bundle, dry_run=True)
        self.assertEqual(output["status"], "dry_run")
        self.assertEqual(ResearchRun.objects.count(), 1)
        self.assertFalse(Series.objects.exists())
        self.assertFalse(DigestRevision.objects.exists())

    def test_visual_validation_and_rendering(self):
        for invalid in [
            {"kind": "script", "title": "Test"},
            {
                "kind": "comparison",
                "title": "Chart",
                "rows": [{"value": float("nan"), "label": "X"}] * 2,
                "unit": "%",
            },
            {
                "kind": "population",
                "title": "Test",
                "label": "Group",
                "count": 9,
                "total": 2,
            },
            {
                "kind": "timeline",
                "title": "Test",
                "rows": [{"label": "<b>", "detail": "Test"}] * 2,
            },
        ]:
            with self.assertRaises(ValueError):
                validate_spec(invalid)
        for spec in [
            {
                "kind": "population",
                "title": "Test",
                "label": "Group",
                "count": 2,
                "total": 3,
            },
            {
                "kind": "comparison",
                "title": "Test",
                "rows": [{"label": "X", "value": 0}, {"label": "Y", "value": 3}],
                "unit": "items",
            },
        ]:
            self.bundle["stories"][0]["explainer"] = spec
            rev = self.submit()
            review(rev, self.editor, approve=True)
            self.assertContains(
                self.client.get(rev.digest.get_absolute_url()), '<meter min="0" max="3"'
            )

    def test_existing_published_edition_retains_a_history_on_first_update(self):
        series = Series.objects.create(slug="legacy", name="Legacy", auto_publish=True)
        old = Digest.objects.create(
            series=series,
            title="Original",
            body_md="Old edition",
            digest_date=date(2026, 4, 1),
            external_id="2026-04-01",
            status="published",
        )
        digest, _ = submit_digest(
            series=series, title="New", digest_date="2026-04-01", body="New edition"
        )
        self.assertEqual(digest.pk, old.pk)
        self.assertEqual(
            list(digest.revisions.values_list("snapshot__title", flat=True)),
            ["New", "Original"],
        )

    def test_non_medical_manual_series_keeps_live_body_and_tags(self):
        series = Series.objects.create(slug="manual", name="Manual")
        options = {
            "series": series,
            "digest_date": "2026-01-01",
            "title": "Manual edition",
        }
        first, _ = submit_digest(**options, body="Original", tags=["first"])
        publish_digest(first)
        item, _ = submit_digest(**options, body="Proposed", tags=["second"])
        self.assertEqual(item.body_md, "Original")
        self.assertFalse(item.tags.filter(slug="second").exists())
        review(item.submitted_revision, self.editor, approve=True)
        first.refresh_from_db()
        self.assertEqual(first.body_md, "Proposed")
        self.assertTrue(first.tags.filter(slug="second").exists())
        self.assertEqual(FeedItem.objects.count(), 1)
