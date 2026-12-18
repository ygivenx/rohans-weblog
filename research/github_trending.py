"""Continue the existing numbered GitHub AI Trending archive."""

from datetime import date

from django.db import transaction

from blog.intake import IntakeError, normalize_structured_payload
from blog.models import Series
from blog.morning_digest import next_edition_number
from publishing.composition import submit_digest

TRENDING = "github-trending"


def title_for(day, number):
    return f"GitHub AI Trending — Edition {number} ({day:%b} {day.day}, {day.year})"


@transaction.atomic
def submit_trending(*, day, number, edited=False, **content):
    """Use the original external ID even if the intake agent didn't use a date."""
    series = (
        Series.objects.select_for_update().filter(slug=TRENDING, is_active=True).first()
    )
    if not series:
        raise IntakeError("The existing GitHub Trending series is required")
    matches = list(series.digests.select_for_update().filter(digest_date=day)[:2])
    if len(matches) > 1:
        raise IntakeError("Multiple Trending editions share this date")
    existing = matches[0] if matches else None
    if not existing and series.digests.filter(external_id=day.isoformat()).exists():
        raise IntakeError("Trending external ID already belongs to another date")
    if number != next_edition_number(TRENDING, day):
        raise IntakeError("Edition number does not match the Trending archive")
    if (
        existing
        and not edited
        and existing.revisions.filter(
            state="pending", snapshot__source="admin"
        ).exists()
    ):
        raise IntakeError("An editor's revision is already pending for this date")
    return submit_digest(
        series=series,
        digest_date=day,
        title=title_for(day, number),
        edition_number=number,
        external_id=existing.external_id if existing else day.isoformat(),
        require_review=edited,
        strict=True,
        **content,
    )


def stage_edited_issue(bundle, *, dry_run=False):
    day = date.fromisoformat(bundle["date"])
    number = bundle["edition_number"]
    if type(number) is not int or number < 1:
        raise IntakeError("Expected a positive edition number")
    content = {
        "edition_headline": bundle["headline"],
        "lede": bundle["lede"],
        "sections": bundle["sections"],
        "top_stories": bundle.get("top_stories"),
        "through_line": bundle.get("through_line", ""),
    }
    if dry_run:
        return normalize_structured_payload(edition_number=number, **content)
    digest, _ = submit_trending(
        day=day,
        number=number,
        edited=True,
        source="admin",
        tags=bundle.get("tags"),
        **content,
    )
    return {
        "url": digest.get_absolute_url(),
        "revision_id": digest.submitted_revision.pk,
        "state": digest.submitted_revision.state,
        "edition_number": number,
    }
