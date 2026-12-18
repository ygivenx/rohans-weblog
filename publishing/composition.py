import re

from django.db import transaction
from blog.models import Series
from .revisions import stage


@transaction.atomic
def submit_digest(
    *,
    series="morning-digest",
    title,
    digest_date,
    body="",
    items=None,
    sections=None,
    edition_headline="",
    edition_number=None,
    lede="",
    tickers=None,
    ticker_label="",
    top_stories=None,
    through_line="",
    also_in_inbox=None,
    also_eyebrow="",
    also_heading="",
    also_cta="",
    meta=None,
    external_id="",
    tags=None,
    source_url="",
    source="api",
    agent=None,
    strict=False,
    require_review=False,
):
    """
    Validate, clean and upsert a Digest. Returns (digest, created).

    Manual series keep their published snapshot live during review.
    """
    from blog.intake import (
        DEFAULT_SERIES_SLUG,
        IntakeError,
        MAX_TITLE_CHARS,
        MAX_BODY_CHARS,
        MAX_TAGS,
        _parse_date,
        normalize_structured_payload,
        structured_payload_to_markdown,
        validate_markdown_body,
        items_to_markdown,
        clean_body,
    )

    if isinstance(series, str):
        series_slug = series.strip() or DEFAULT_SERIES_SLUG
        series_obj = (
            Series.objects.select_for_update()
            .filter(slug=series_slug, is_active=True)
            .first()
        )
        if not series_obj:
            raise IntakeError(f"unknown or inactive series '{series_slug}'")
    else:
        series_obj = Series.objects.select_for_update().get(pk=series.pk)
        if not series_obj.is_active:
            raise IntakeError("Inactive series")

    title = (title or "").strip()
    if not title:
        raise IntakeError("'title' is required")
    if len(title) > MAX_TITLE_CHARS:
        raise IntakeError(f"'title' exceeds {MAX_TITLE_CHARS} characters")

    parsed_date = _parse_date(digest_date)

    structured_payload = {}
    if sections is not None:
        structured_payload = normalize_structured_payload(
            sections,
            edition_headline=edition_headline,
            edition_number=edition_number,
            lede=lede,
            tickers=tickers,
            ticker_label=ticker_label,
            top_stories=top_stories,
            through_line=through_line,
            also_in_inbox=also_in_inbox,
            also_eyebrow=also_eyebrow,
            also_heading=also_heading,
            also_cta=also_cta,
            meta=meta,
        )
        body = structured_payload_to_markdown(structured_payload)
    else:
        if strict and body:
            validate_markdown_body(body)
        if items:
            if not isinstance(items, list):
                raise IntakeError("'items' must be a list")
            body = (body + "\n\n" if body else "") + items_to_markdown(items)
    if not (body or "").strip():
        raise IntakeError("provide 'sections', 'body', or 'items'")
    if len(body) > MAX_BODY_CHARS:
        raise IntakeError(f"content exceeds {MAX_BODY_CHARS} characters")

    if source_url and not re.match(r"^https?://", source_url, re.IGNORECASE):
        raise IntakeError("'source_url' must be http(s)")

    tag_list = [t.strip() for t in (tags or []) if str(t).strip()][:MAX_TAGS]
    external_id = (external_id or parsed_date.isoformat())[:255]
    body = clean_body(body)
    title = clean_body(title)[:MAX_TITLE_CHARS]

    snapshot = {
        "title": title,
        "digest_date": parsed_date.isoformat(),
        "body_md": body,
        "payload_json": structured_payload,
        "tags": tag_list,
        "source_url": source_url,
        "source": source,
        "agent_id": agent.pk if agent else None,
    }
    try:
        return stage(series_obj, external_id, snapshot, require_review=require_review)
    except ValueError as exc:
        raise IntakeError(str(exc)) from exc
