from datetime import date

from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.text import slugify

from blog.models import Digest, Tag
from research.runs import current_run
from .distribution import publish_live
from .explainers import stories, validate_spec
from .models import DigestRevision, VisualExplainer

MEDICAL = "medical-weekly"


def apply_snapshot(digest, snapshot):
    for field in (
        "title",
        "body_md",
        "payload_json",
        "source",
        "agent_id",
        "source_url",
    ):
        setattr(digest, field, snapshot[field])
    digest.digest_date = date.fromisoformat(snapshot["digest_date"])


def save_snapshot(digest, snapshot):
    apply_snapshot(digest, snapshot)
    digest.save()
    tags = []
    for name in [digest.series.slug, *snapshot["tags"]]:
        slug = slugify(name)[:50]
        if not slug:
            continue
        tag = (
            Tag.objects.filter(slug=slug).first()
            or Tag.objects.filter(name__iexact=name).first()
        )
        if not tag:
            tag, _ = Tag.objects.get_or_create(slug=slug, defaults={"name": name[:50]})
        tags.append(tag)
    digest.tags.set(tags)


def _validate_medical_evidence(run, payload, *, require_submitted=True):
    if (
        not run
        or run.pipeline != MEDICAL
        or (require_submitted and run.status != "submitted")
    ):
        raise ValueError("A completed medical run is required")
    refs = set(run.findings.filter(selected=True).values_list("url", flat=True))
    items = list(stories(payload))
    if not items or len(items) != len(refs):
        raise ValueError("Incomplete medical evidence")
    for item in items:
        if item["url"] not in refs or item["url"] not in [
            s["url"] for s in item["sources"]
        ]:
            raise ValueError("Medical citation does not match the research run")
        refs.remove(item["url"])
        validate_spec(item.get("explainer"))


def stage(series, external_id, snapshot, *, require_review=False):
    """Caller holds the series lock, including on a concurrent first submission."""
    run = current_run()
    if series.slug == MEDICAL and (not run or run.pipeline != MEDICAL):
        raise ValueError("Medical Weekly requires a research run and editorial review")
    digest = (
        Digest.objects.select_for_update()
        .filter(series=series, external_id=external_id)
        .first()
    )
    created = digest is None
    if created:
        digest = Digest(series=series, external_id=external_id)
    live = digest.status == Digest.STATUS_PUBLISHED
    if live and not digest.revisions.exists():
        # Preserve an edition published before revision tracking was installed.
        DigestRevision.objects.create(
            digest=digest,
            state="approved",
            reviewed_at=digest.published_at,
            snapshot={
                "title": digest.title,
                "body_md": digest.body_md,
                "payload_json": digest.payload_json,
                "digest_date": digest.digest_date.isoformat(),
                "source": digest.source,
                "agent_id": digest.agent_id,
                "source_url": digest.source_url,
                "tags": list(digest.tags.values_list("name", flat=True)),
            },
        )
    external_agent = snapshot.get("agent_id") is not None
    if (
        external_agent
        and not created
        and digest.revisions.filter(state="pending")
        .filter(Q(run__isnull=False) | Q(snapshot__source="admin"))
        .exists()
    ):
        raise ValueError(
            "External agents cannot supersede a pending internal or editor revision"
        )
    auto = (
        not require_review
        and not external_agent
        and series.auto_publish
        and (created or live)
    )
    if auto and series.slug == MEDICAL:
        _validate_medical_evidence(
            run, snapshot["payload_json"], require_submitted=False
        )
    if not live or auto:
        save_snapshot(digest, snapshot)
    digest.revisions.filter(state="pending").update(state="superseded")
    rev = DigestRevision.objects.create(
        digest=digest,
        run=run,
        snapshot=snapshot,
        state="approved" if auto else "pending",
        reviewed_at=timezone.now() if auto else None,
    )
    VisualExplainer.objects.bulk_create(
        [
            VisualExplainer(revision=rev, anchor=item["anchor"], spec=item["explainer"])
            for item in stories(snapshot["payload_json"])
            if item.get("explainer")
        ]
    )
    if auto:
        publish_live(digest)
    digest.submitted_revision = rev
    return digest, created


@transaction.atomic
def review(revision, reviewer, *, approve):
    if not reviewer.has_perm(
        "publishing.change_digestrevision"
    ) or not reviewer.has_perm("blog.change_digest"):
        raise PermissionError("Digest and revision permissions are required")
    digest = Digest.objects.select_for_update().get(pk=revision.digest_id)
    rev = DigestRevision.objects.select_for_update().get(pk=revision.pk)
    if rev.state != "pending":
        raise ValueError("This revision is no longer pending")
    if approve:
        if not digest.series.is_active:
            raise ValueError("Cannot publish an inactive series")
        if digest.series.slug == MEDICAL:
            _validate_medical_evidence(
                rev.run if rev.run_id else None,
                rev.snapshot["payload_json"],
                require_submitted=True,
            )
        save_snapshot(digest, rev.snapshot)
        publish_live(digest)
    rev.state = "approved" if approve else "rejected"
    rev.reviewer = reviewer
    rev.reviewed_at = timezone.now()
    rev.save(update_fields=["reviewer", "reviewed_at", "state"])
    return digest


@transaction.atomic
def publish_digest(digest):
    """Compatibility path for ordinary drafts. Medical approvals require a specific revision."""
    if digest.series.slug == MEDICAL:
        raise ValueError("Review the medical revision before publication")
    Digest.objects.select_for_update().get(pk=digest.pk)
    if digest.status == Digest.STATUS_DRAFT:
        pending = digest.revisions.filter(state="pending").first()
        if pending:
            matches = all(
                getattr(digest, k) == pending.snapshot[k]
                for k in ("title", "body_md", "payload_json")
            )
            pending.state = "approved" if matches else "superseded"
            pending.reviewed_at = timezone.now()
            pending.save(update_fields=["state", "reviewed_at"])
    return publish_live(digest)
