from unittest.mock import patch

from django.test import TestCase
from .models import ResearchRun, ResearchSource
from .pipelines.medical import collect_sources
from .runs import tracked, record_usage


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
