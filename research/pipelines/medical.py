"""Editor-curated inputs only. Separate collection from repeatable draft composition."""

from datetime import date

from django.db import transaction

from blog.models import Series
from publishing.composition import submit_digest
from publishing.explainers import text, validate_spec
from publishing.revisions import MEDICAL
from research.collectors.medical import collect
from research.models import ResearchRun
from research.runs import record_findings, tracked


@tracked("medical-sources")
def collect_sources(*, identifiers, dry_run=False):
    rows = collect(identifiers)
    record_findings(rows)
    return {
        "status": "dry_run" if dry_run else "collected",
        "fetched": len(rows),
        "sources": [{"id": r["identifier"], "title": r["title"]} for r in rows],
    }


def compose(bundle, findings):
    if not isinstance(bundle, dict) or not isinstance(bundle.get("stories"), list):
        raise ValueError("Expected an edition with a stories list")
    if not 1 <= len(bundle["stories"]) <= 25:
        raise ValueError("Expected 1–25 stories")
    selected = []
    items = []
    for story in bundle["stories"]:
        if not isinstance(story, dict):
            raise ValueError("Expected a story object")
        identifier = str(story.get("id", "")).upper()
        finding = findings.get(identifier)
        if not finding or finding in selected:
            raise ValueError(
                "Each story needs a distinct identifier from the specified source run"
            )
        selected.append(finding)
        source = f"PMID {identifier}" if finding.source.kind == "pubmed" else identifier
        items.append(
            {
                "title": text(story.get("title"), 160),
                "summary": text(story.get("summary"), 2000),
                "url": finding.url,
                "sources": [{"name": source, "url": finding.url}],
                "explainer": validate_spec(story.get("explainer")),
            }
        )
    return selected, {
        "title": text(bundle.get("title"), 200),
        "digest_date": date.fromisoformat(text(bundle.get("date"), 10)),
        "sections": [
            {"heading": text(bundle.get("heading", "Research"), 80), "items": items}
        ],
        "source": "admin",
        "strict": True,
    }


@tracked(MEDICAL)
def stage_medical(*, replay, bundle, dry_run=False):
    source_run = ResearchRun.objects.filter(
        pk=replay, pipeline="medical-sources", status="collected"
    ).first()
    if not source_run:
        raise ValueError("Select a completed medical source run")
    findings = {
        row.source.identifier: row
        for row in source_run.findings.select_related("source")
    }
    selected, edition = compose(bundle, findings)
    summary = {"selected": len(selected), "date": edition["digest_date"].isoformat()}
    if dry_run:
        from blog.intake import normalize_structured_payload

        normalize_structured_payload(edition["sections"])
        return {**summary, "status": "dry_run"}
    record_findings(
        {
            "kind": f.source.kind,
            "identifier": f.source.identifier,
            "title": f.title,
            "url": f.url,
            "evidence": f.evidence,
        }
        for f in selected
    )
    with transaction.atomic():
        series, _ = Series.objects.get_or_create(
            slug=MEDICAL, defaults={"name": "Medical Weekly", "auto_publish": False}
        )
        digest, created = submit_digest(series=series, **edition)
    return {
        **summary,
        "status": "submitted",
        "created": created,
        "digest_id": digest.pk,
        "revision_id": digest.submitted_revision.pk,
        "revision_state": digest.submitted_revision.state,
        "digest_status": digest.status,
    }
