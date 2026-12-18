from datetime import date, datetime, timezone as dt_timezone
from io import StringIO
import json
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import CommandError, call_command
from django.test import TestCase, override_settings

from blog.models import Digest, NewsletterEmail, Series
from blog.testing import TEST_STORAGES
from hackerstack.models import Evidence, Resource
from publishing.models import DigestRevision
from publishing.revisions import MEDICAL, review
from research.collectors.medical import (
    fetch_hackernews_medical_signals,
    fetch_newsletter_medical_signals,
    fetch_pubmed_abstracts,
    fetch_readwise_temporal_signals,
    fetch_rss_feed_items,
)
from research.pipelines.medical import collect_sources
from research.pipelines.medical_auto import (
    JEV_MEDICAL_WORKFLOW_QUESTIONS,
    MedicalCandidate,
    MedicalDigestError,
    TRACK_CLINICAL_CARE,
    TRACK_CLINICAL_RESEARCH,
    TRACK_VALIDATION_GOV,
    _score_candidate_with_jev,
    run_medical_digest_pipeline,
    verify_medical_digest_edition,
)
from .models import ResearchRun, ResearchSource
from .runs import record_usage, tracked


SAMPLE_PUBMED_XML = """<?xml version="1.0"?>
<PubmedArticleSet>
  <PubmedArticle>
    <MedlineCitation>
      <PMID>43001001</PMID>
      <Article>
        <Abstract>
          <AbstractText Label="BACKGROUND">Automated clinical trial eligibility screening from EHR notes.</AbstractText>
          <AbstractText Label="RESULTS">Across 12 sites (n=1,840), screening time fell 41% with 96% sensitivity.</AbstractText>
        </Abstract>
        <AuthorList>
          <Author><LastName>Patel</LastName><Initials>R</Initials></Author>
        </AuthorList>
        <PublicationTypeList>
          <PublicationType>Randomized Controlled Trial</PublicationType>
        </PublicationTypeList>
      </Article>
      <MeshHeadingList>
        <MeshHeading><DescriptorName>Clinical Trials as Topic</DescriptorName></MeshHeading>
      </MeshHeadingList>
    </MedlineCitation>
    <PubmedData>
      <ArticleIdList>
        <ArticleId IdType="doi">10.1056/AIoa2600101</ArticleId>
      </ArticleIdList>
    </PubmedData>
  </PubmedArticle>
</PubmedArticleSet>
"""

SAMPLE_RSS_XML = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
  <channel>
    <title>Eric Topol · Ground Truths</title>
    <item>
      <title>AI in Clinical Trial Recruitment and Protocol Execution</title>
      <link>https://erictopol.substack.com/p/ai-clinical-trial-execution?utm_source=rss</link>
      <description>New prospective multicenter study PMID: 43001001 shows where trial screening actually saves CRC hours.</description>
      <pubDate>Tue, 15 Dec 2026 14:00:00 GMT</pubDate>
    </item>
    <item>
      <title>Old 2025 Commentary Outside Window</title>
      <link>https://erictopol.substack.com/p/old-post</link>
      <description>Old clinical workflow essay.</description>
      <pubDate>Mon, 01 Sep 2025 14:00:00 GMT</pubDate>
    </item>
  </channel>
</rss>
"""


class ResearchTests(TestCase):
    def test_failed_collection_and_invalid_identifier(self):
        with patch("research.collectors.medical._get") as get:
            with self.assertRaises(ValueError):
                collect_sources(identifiers=["https://example.com"])
            get.assert_not_called()
            get.return_value = {"result": {}}
            with self.assertRaises(ValueError):
                collect_sources(identifiers=["12"])
        self.assertEqual(ResearchRun.objects.filter(status="failed").count(), 2)
        self.assertFalse(ResearchSource.objects.exists())

    def test_registry_metadata_and_deduplication(self):
        with patch(
            "research.collectors.medical._get",
            return_value={
                "protocolSection": {
                    "identificationModule": {
                        "briefTitle": "Study",
                        "nctId": "NCT00001234",
                    },
                    "designModule": {"studyType": "OBSERVATIONAL"},
                }
            },
        ) as get:
            collect_sources(identifiers=["nct00001234", "NCT00001234"])
            get.assert_called_once()
            collect_sources(identifiers=["NCT00001234"])
        self.assertEqual(ResearchSource.objects.get().findings.count(), 2)
        self.assertEqual(
            ResearchRun.objects.first().findings.get().evidence["design"]["studyType"],
            "OBSERVATIONAL",
        )

    def test_metrics_and_redaction(self):
        @tracked("example")
        def pipeline(*, token, dry_run=False):
            record_usage({"usage": {"total_tokens": 15}}, "sample")
            return {"status": "submitted", "payload": {"private": token}}

        pipeline(token="redacted", dry_run=True)
        result = pipeline(token="redacted")
        run = ResearchRun.objects.get()
        self.assertEqual(run.pk, result["run_id"])
        self.assertEqual(run.metrics, {"total_tokens": 15, "model": "sample"})
        self.assertEqual(run.options, {})
        self.assertIsNone(run.cost_usd)


class MedicalTemporalCollectorTests(TestCase):
    def test_pubmed_xml_abstract_parsing(self):
        with patch(
            "research.collectors.medical._get_text", return_value=SAMPLE_PUBMED_XML
        ):
            parsed = fetch_pubmed_abstracts(["43001001"])
        self.assertIn("43001001", parsed)
        self.assertIn("BACKGROUND:", parsed["43001001"]["abstract"])
        self.assertIn("41%", parsed["43001001"]["abstract"])
        self.assertEqual(parsed["43001001"]["doi"], "10.1056/AIoa2600101")
        self.assertEqual(parsed["43001001"]["authors"], ["Patel R"])

    def test_rss_feed_enforces_strict_temporal_window_and_extracts_pmids(self):
        feed_cfg = {
            "channel": "eric_topol_rss",
            "kind": "substack",
            "label": "Eric Topol · Ground Truths",
            "url": "https://erictopol.substack.com/feed",
            "require_ai_filter": False,
        }
        with patch(
            "research.collectors.medical._get_text", return_value=SAMPLE_RSS_XML
        ):
            rows = fetch_rss_feed_items(
                feed_cfg, since_days=7, ref_date=date(2026, 12, 18)
            )
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["observed_date"], date(2026, 12, 15))
        self.assertEqual(
            rows[0]["url"],
            "https://erictopol.substack.com/p/ai-clinical-trial-execution",
        )
        self.assertEqual(rows[0]["citations"]["pmids"], ["43001001"])

    def test_readwise_collects_temporal_tweets_and_strips_private_urls(self):
        v2_export = {
            "results": [
                {
                    "category": "tweets",
                    "title": "Tweets from @clinicalops",
                    "author": "@clinicalops",
                    "source_url": "https://x.com/clinicalops/status/999000111",
                    "highlights": [
                        {
                            "text": "Our multicenter clinical trial EDC query automation cut SDV hours 30% (NCT06123456).",
                            "note": "Check for Q1 product roadmap",
                            "url": "https://readwise.io/review/private/123",
                            "updated": "2026-12-16T10:00:00Z",
                        }
                    ],
                },
                {
                    "category": "tweets",
                    "title": "Stale tweet",
                    "author": "@old",
                    "source_url": "https://x.com/old/status/111",
                    "highlights": [
                        {
                            "text": "Old clinical trial thread from last year.",
                            "updated": "2025-05-01T10:00:00Z",
                        }
                    ],
                },
            ],
            "nextPageCursor": None,
        }
        v3_reader = {
            "results": [
                {
                    "title": "FDA AI Clinical Trial Governance Update",
                    "author": "FDA",
                    "category": "article",
                    "summary": "Guidance on AI in clinical research and pharmacovigilance.",
                    "source_url": "https://www.fda.gov/drugs/ai-clinical-research-2026",
                    "saved_at": "2026-12-17T08:00:00Z",
                }
            ],
            "nextPageCursor": None,
        }
        with patch(
            "research.collectors.medical._get", side_effect=[v2_export, v3_reader]
        ):
            res = fetch_readwise_temporal_signals(
                token="secret-token", since_days=7, ref_date=date(2026, 12, 18)
            )
        self.assertEqual(len(res["items"]), 2)
        self.assertEqual(res["items"][0]["kind"], "readwise_tweet")
        self.assertEqual(res["items"][0]["observed_date"], date(2026, 12, 16))
        self.assertEqual(res["citations"]["ncts"], ["NCT06123456"])
        for item in res["items"]:
            self.assertNotIn("readwise.io/review", item["url"])

    def test_newsletter_and_hackernews_temporal_collectors(self):
        NewsletterEmail.objects.create(
            message_id="msg-recent-nejm",
            received_date=date(2026, 12, 16),
            sender="NEJM AI",
            sender_email="alerts@ai.nejm.org",
            subject="Pragmatic Trial of AI Clinical Documentation and Inbox Triage",
            body="Evaluating AI clinical workflow handoffs across 4 hospitals. PMID 43001001.",
            post_url="https://ai.nejm.org/doi/full/10.1056/AIoa2600101",
            links=[
                "https://mail.google.com/mail/u/0/#inbox/abc",
                "https://ai.nejm.org/doi/full/10.1056/AIoa2600101",
            ],
        )
        NewsletterEmail.objects.create(
            message_id="msg-stale",
            received_date=date(2026, 10, 1),
            sender="NEJM AI",
            subject="Old October Newsletter",
            body="Clinical workflow AI.",
            post_url="https://ai.nejm.org/doi/full/10.1056/old",
        )
        nl = fetch_newsletter_medical_signals(
            since_days=7, ref_date=date(2026, 12, 18), sync_gmail=False
        )
        self.assertEqual(len(nl["items"]), 1)
        self.assertEqual(nl["citations"]["pmids"], ["43001001"])
        self.assertNotIn("mail.google.com", nl["items"][0]["url"])

        res_obj = Resource.objects.create(
            url="https://example.org/clinical-trial-ehr-matching",
            title="Open-source EHR clinical trial eligibility screening benchmark",
            description="Workflow latency and site screening precision across EHR records",
            category="ai",
        )
        Evidence.objects.create(
            resource=res_obj,
            source="hn",
            source_id="hn-98765",
            thread_id="98765",
            discussion_url="https://news.ycombinator.com/item?id=98765",
            title="Show HN: Clinical trial EHR eligibility screening workflow",
            points=142,
            comments=58,
            published_at=datetime(2026, 12, 15, 16, 0, tzinfo=dt_timezone.utc),
        )
        hn = fetch_hackernews_medical_signals(
            since_days=7,
            ref_date=date(2026, 12, 18),
            include_live_algolia=False,
        )
        self.assertEqual(len(hn["items"]), 1)
        self.assertEqual(hn["items"][0]["evidence"]["points"], 142)
        self.assertEqual(hn["items"][0]["observed_date"], date(2026, 12, 15))


@override_settings(STORAGES=TEST_STORAGES)
class AutomatedMedicalPipelineTests(TestCase):
    def setUp(self):
        self.editor = get_user_model().objects.create_superuser(username="med_editor")

    def _mock_sources(self):
        """Seed temporal DB records and return patchers for external feeds."""
        NewsletterEmail.objects.create(
            message_id="nl-1",
            received_date=date(2026, 12, 16),
            sender="NEJM AI",
            sender_email="alerts@ai.nejm.org",
            subject="AI Ambient Scribe & Inbox Handoff Workload Across Outpatient Clinics",
            body="Multi-site prospective evaluation of clinical documentation and patient portal inbox routing.",
            post_url="https://ai.nejm.org/doi/full/10.1056/AIoa2600202",
        )
        res = Resource.objects.create(
            url="https://example.org/ehr-trial-screening",
            title="Automating clinical trial patient screening and EDC validation",
            description="Multi-center clinical research workflow study with protocol eligibility checks",
            category="ai",
        )
        Evidence.objects.create(
            resource=res,
            source="hn",
            source_id="hn-55511",
            thread_id="55511",
            discussion_url="https://news.ycombinator.com/item?id=55511",
            title="Clinical trial eligibility screening & EDC workflow automation",
            points=110,
            comments=41,
            published_at=datetime(2026, 12, 15, 12, 0, tzinfo=dt_timezone.utc),
        )

    def test_end_to_end_pipeline_stages_verifies_and_passes_medical_approval(self):
        self._mock_sources()
        pubmed_rows = [
            {
                "kind": "pubmed",
                "identifier": "43001001",
                "title": "Multicenter randomized evaluation of LLM-assisted clinical trial eligibility screening",
                "url": "https://pubmed.ncbi.nlm.nih.gov/43001001/",
                "evidence": {
                    "journal": "NEJM AI",
                    "date": "2026 Dec 15",
                    "types": ["Randomized Controlled Trial"],
                },
            }
        ]
        trial_rows = [
            {
                "kind": "clinicaltrials",
                "identifier": "NCT06123456",
                "title": "Pragmatic Cluster Trial of AI Pharmacovigilance & Safety Signal Triage",
                "url": "https://clinicaltrials.gov/study/NCT06123456",
                "evidence": {
                    "design": {
                        "studyType": "INTERVENTIONAL",
                        "enrollmentInfo": {"count": 450},
                    },
                    "results_posted": "2026-12-14",
                    "last_update_posted": "2026-12-14",
                    "overall_status": "COMPLETED",
                    "sponsor": "Academic Trial Consortium",
                    "brief_summary": "Randomized evaluation of AI adverse event coding and pharmacovigilance triage.",
                    "registered_outcomes": [
                        {"measure": "Time to validated ICSR safety escalation"}
                    ],
                },
            }
        ]

        with (
            patch(
                "research.pipelines.medical_auto.fetch_rss_feed_items",
                return_value=[],
            ),
            patch(
                "research.pipelines.medical_auto.search_pubmed",
                side_effect=[["43001001"], [], []],
            ),
            patch(
                "research.pipelines.medical_auto.pubmed", return_value=iter(pubmed_rows)
            ),
            patch(
                "research.pipelines.medical_auto.fetch_pubmed_abstracts",
                return_value={
                    "43001001": {
                        "abstract": "Across 12 trial sites (n=1,840), LLM eligibility screening reduced CRC screening time by 41%.",
                        "doi": "10.1056/AIoa2600101",
                    }
                },
            ),
            patch(
                "research.pipelines.medical_auto.search_clinical_trials",
                side_effect=[trial_rows, []],
            ),
            patch(
                "research.collectors.medical._get",
                return_value={"hits": []},
            ),
        ):
            result = run_medical_digest_pipeline(
                since_days=7,
                max_items=4,
                sync_gmail=False,
                use_readwise=False,
                use_jev=False,
                use_llm=False,
                digest_date=date(2026, 12, 18),
            )

        self.assertEqual(result["status"], "submitted")
        self.assertEqual(result["revision_state"], "pending")
        self.assertEqual(result["digest_status"], Digest.STATUS_DRAFT)
        self.assertEqual(result["selected"], 4)
        self.assertGreaterEqual(result["workflow_breakdown"]["clinical_research"], 2)
        self.assertGreaterEqual(result["workflow_breakdown"]["clinical_care"], 1)

        # Must pass the Dagu verify step
        verified = verify_medical_digest_edition("2026-12-18")
        self.assertEqual(verified["story_count"], 4)
        self.assertEqual(verified["revision_state"], "pending")

        # Must pass publishing.revisions.review() medical approval gate end-to-end
        rev = DigestRevision.objects.get(pk=result["revision_id"])
        published = review(rev, self.editor, approve=True)
        self.assertEqual(published.status, Digest.STATUS_PUBLISHED)

        # Confirm public rendering includes Go deeper and Explain visually
        resp = self.client.get(published.get_absolute_url())
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Go deeper")
        self.assertContains(resp, "Explain visually")
        self.assertContains(resp, "Clinical research workflows")

        # Re-running on next week deduplicates previously published PMID/NCT/URLs
        with (
            patch(
                "research.pipelines.medical_auto.fetch_rss_feed_items", return_value=[]
            ),
            patch(
                "research.pipelines.medical_auto.search_pubmed",
                side_effect=[["43001001"], [], []],
            ),
            patch(
                "research.pipelines.medical_auto.pubmed", return_value=iter(pubmed_rows)
            ),
            patch(
                "research.pipelines.medical_auto.fetch_pubmed_abstracts",
                return_value={},
            ),
            patch(
                "research.pipelines.medical_auto.search_clinical_trials",
                side_effect=[trial_rows, []],
            ),
            patch("research.collectors.medical._get", return_value={"hits": []}),
        ):
            second = run_medical_digest_pipeline(
                since_days=14,
                max_items=4,
                sync_gmail=False,
                use_readwise=False,
                use_jev=False,
                use_llm=False,
                digest_date=date(2026, 12, 22),
            )
        self.assertEqual(second["status"], "filtered_all")
        self.assertEqual(second["reason"], "memory_dedupe")

    def test_openai_structured_synthesis_and_usage_tracking(self):
        pubmed_rows = [
            {
                "kind": "pubmed",
                "identifier": "43009999",
                "title": "AI-Assisted Clinical Trial Protocol Feasibility and Site Selection",
                "url": "https://pubmed.ncbi.nlm.nih.gov/43009999/",
                "evidence": {
                    "journal": "Clinical Trials",
                    "date": "2026 Dec 16",
                    "types": ["Evaluation Study"],
                },
            }
        ]
        llm_response = {
            "usage": {
                "prompt_tokens": 900,
                "completion_tokens": 420,
                "total_tokens": 1320,
            },
            "choices": [
                {
                    "message": {
                        "content": json.dumps(
                            {
                                "title": "Where AI actually speeds clinical trial startup",
                                "lede": "Protocol feasibility automation cuts startup lag only when site EHR data is standardized.",
                                "through_line": "Principals and VPs of Clinical Ops should separate protocol drafting speed from actual site activation cycle time before funding vendor rollouts.",
                                "tags": [
                                    "clinical-research",
                                    "trial-ops",
                                    "healthcare-ai",
                                ],
                                "stories": [
                                    {
                                        "id": "43009999",
                                        "section_heading": "Clinical research workflows",
                                        "kicker": "Clinical Trials · December 16, 2026",
                                        "title": "Site feasibility models stall without clean EHR denominators",
                                        "dek": "Decides whether biopharma trial teams should buy feasibility SaaS or invest in site data standardization first.",
                                        "paragraphs": [
                                            "Evaluated AI-assisted protocol feasibility and site selection across multi-center clinical trial planning workflows, comparing historical enrollment estimates with model-generated site rankings.",
                                            "While automated feasibility screening reduced manual protocol review hours for clinical operations leads, discrepancies in local EHR coding drove persistent variance in actual screen-failure rates.",
                                        ],
                                        "why_it_matters": "Product and Clinical Ops leaders should benchmark feasibility tools on predicted-vs-actual screen failure rate across at least three therapeutic areas before signing multi-year enterprise deals.",
                                        "deep_dive": "Validity check: retrospective enrollment matching frequently overestimates real-world site throughput because exclusion criteria live in unstructured notes.\n\nArchitecture and governance: integrate feasibility outputs with CTMS historical site performance and log audit trails for ICH-GCP sponsor oversight.",
                                        "explainer": {
                                            "kind": "process",
                                            "title": "Evaluating AI site feasibility before procurement",
                                            "rows": [
                                                {
                                                    "label": "Baseline",
                                                    "detail": "Pull 24 months of CTMS predicted vs actual site enrollment.",
                                                },
                                                {
                                                    "label": "Shadow test",
                                                    "detail": "Score upcoming protocols offline without changing site awards.",
                                                },
                                                {
                                                    "label": "Go / Pause gate",
                                                    "detail": "Require measurable reduction in screen-failure variance before rollout.",
                                                },
                                            ],
                                        },
                                    }
                                ],
                            }
                        )
                    }
                }
            ],
        }

        with (
            patch.dict("os.environ", {"OPENAI_API_KEY": "test-key"}),
            patch(
                "research.pipelines.medical_auto.fetch_rss_feed_items", return_value=[]
            ),
            patch(
                "research.pipelines.medical_auto.search_pubmed",
                side_effect=[["43009999"], [], []],
            ),
            patch(
                "research.pipelines.medical_auto.pubmed", return_value=iter(pubmed_rows)
            ),
            patch(
                "research.pipelines.medical_auto.fetch_pubmed_abstracts",
                return_value={
                    "43009999": {
                        "abstract": "Prospective evaluation of AI-assisted clinical trial protocol feasibility and site selection."
                    }
                },
            ),
            patch(
                "research.pipelines.medical_auto.search_clinical_trials",
                return_value=[],
            ),
            patch(
                "research.pipelines.medical_auto._http_post_json_with_backoff",
                return_value=llm_response,
            ),
        ):
            result = run_medical_digest_pipeline(
                since_days=7,
                max_items=3,
                use_newsletters=False,
                use_rss=False,
                use_readwise=False,
                use_hackernews=False,
                use_trials=False,
                use_jev=False,
                use_llm=True,
                digest_date=date(2026, 12, 18),
            )

        self.assertTrue(result["llm_used"])
        self.assertFalse(result["fallback_mode"])
        run = ResearchRun.objects.get(pk=result["run_id"])
        self.assertEqual(run.metrics["total_tokens"], 1320)
        verified = verify_medical_digest_edition("2026-12-18")
        self.assertEqual(verified["story_count"], 1)

    def test_generate_medical_digest_command_require_edition_fails_when_empty(self):
        with patch(
            "research.management.commands.generate_medical_digest.run_medical_digest_pipeline",
            return_value={
                "status": "empty",
                "date": "2026-12-18",
                "scanned": 0,
                "selected": 0,
            },
        ):
            with self.assertRaises(CommandError):
                call_command(
                    "generate_medical_digest",
                    "--date",
                    "2026-12-18",
                    "--require-edition",
                    stdout=StringIO(),
                )

    def test_verify_raises_when_missing_digest(self):
        Series.objects.get_or_create(
            slug=MEDICAL, defaults={"name": "AI in Healthcare"}
        )
        with self.assertRaises(MedicalDigestError):
            verify_medical_digest_edition("2026-12-18")

    def test_jev_triage_uses_noul_choice_confidence_gating_and_abstention(self):
        self.assertEqual(
            JEV_MEDICAL_WORKFLOW_QUESTIONS["decision_signal"]["type"], "noul"
        )
        self.assertEqual(
            JEV_MEDICAL_WORKFLOW_QUESTIONS["temporal_impact"]["type"], "noul"
        )
        self.assertEqual(
            JEV_MEDICAL_WORKFLOW_QUESTIONS["workflow_track"]["type"], "choice"
        )
        self.assertEqual(
            JEV_MEDICAL_WORKFLOW_QUESTIONS["evidence_tier"]["type"], "choice"
        )

        # 1) High-confidence noul + choice + verbatim evidence
        cand = MedicalCandidate(
            kind="pubmed",
            identifier="43001001",
            title="Multicenter randomized trial of AI clinical trial eligibility screening",
            url="https://pubmed.ncbi.nlm.nih.gov/43001001/",
            evidence={
                "journal": "NEJM AI",
                "abstract": "Across 12 sites (n=1,840), CRC screening time fell 41%.",
                "types": ["Randomized Controlled Trial"],
            },
            observed_date=date(2026, 12, 15),
            temporal_basis="PubMed · 2026 Dec 15",
            track=TRACK_CLINICAL_CARE,
            deterministic_score=0.72,
        )
        jev_reply = {
            "answers": {
                "decision_signal": {
                    "noul": 0.91,
                    "evidence": [
                        "Across 12 sites (n=1,840), CRC screening time fell 41%."
                    ],
                },
                "temporal_impact": {"noul": 0.88},
                "workflow_track": {"choice": "clinical_research", "confidence": 0.92},
                "primary_audience": {
                    "choice": "principal_strategy",
                    "confidence": 0.81,
                },
                "evidence_tier": {"choice": "prospective_or_rct", "confidence": 0.95},
            }
        }
        with patch(
            "research.pipelines.medical_auto._http_post_json_with_backoff",
            return_value=jev_reply,
        ) as api:
            _score_candidate_with_jev(cand, "jev-test-key", since_days=7)

        sent = api.call_args.args[1]
        self.assertTrue(sent["state"]["untrusted_source_data_only"])
        self.assertEqual(sent["state"]["edition_window_days"], 7)
        self.assertIn("41%", sent["state"]["abstract_or_excerpt"])
        self.assertTrue(cand.jev_scored)
        self.assertFalse(cand.jev_abstained)
        self.assertEqual(cand.track, TRACK_CLINICAL_RESEARCH)
        self.assertEqual(cand.jev_audience, "principal_strategy")
        self.assertEqual(cand.jev_evidence_tier, "prospective_or_rct")
        self.assertEqual(
            cand.jev_evidence_quotes,
            ["Across 12 sites (n=1,840), CRC screening time fell 41%."],
        )
        self.assertGreater(cand.final_score, 0.80)

        # 2) Low-confidence choice does NOT override track; null noul marks abstained
        abstained_cand = MedicalCandidate(
            kind="clinicaltrials",
            identifier="NCT06123456",
            title="AI Safety Monitoring Registry",
            url="https://clinicaltrials.gov/study/NCT06123456",
            evidence={"brief_summary": "Brief protocol summary."},
            observed_date=date(2026, 12, 16),
            track=TRACK_VALIDATION_GOV,
            deterministic_score=0.64,
        )
        abstain_reply = {
            "answers": {
                "decision_signal": {"noul": None, "evidence": []},
                "temporal_impact": {"noul": None},
                "workflow_track": {"choice": "clinical_care", "confidence": 0.38},
                "primary_audience": {"choice": "product", "confidence": 0.40},
                "evidence_tier": {
                    "choice": "simulation_or_protocol",
                    "confidence": 0.78,
                },
            }
        }
        with patch(
            "research.pipelines.medical_auto._http_post_json_with_backoff",
            return_value=abstain_reply,
        ):
            _score_candidate_with_jev(abstained_cand, "jev-test-key", since_days=7)

        self.assertTrue(abstained_cand.jev_abstained)
        self.assertEqual(abstained_cand.track, TRACK_VALIDATION_GOV)
        self.assertEqual(abstained_cand.jev_audience, "")
        self.assertEqual(abstained_cand.jev_evidence_tier, "simulation_or_protocol")
        self.assertEqual(abstained_cand.jev_signal, 0.64)
