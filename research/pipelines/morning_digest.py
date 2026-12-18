import os
import sys
from datetime import date
from hashlib import sha256

from django.conf import settings
from blog.models import NewsletterEmail
from django.utils import timezone
from publishing.composition import submit_digest
from research.runs import record_findings, tracked


@tracked("morning-digest")
def run_morning_digest_pipeline(
    *,
    label=None,
    since_days=1,
    unseen_only=False,
    limit=40,
    min_signal=0.65,
    max_items=9,
    use_jev=True,
    rescore=False,
    sync_gmail=True,
    refresh_cache=False,
    include_markets=None,
    dry_run=False,
    digest_date=None,
    model=None,
):
    """End-to-end Gmail cache -> Jev full-content triage -> URL unwrap -> OpenAI synthesis -> Morning Digest."""
    from blog import morning_digest as morning

    today = digest_date or timezone.now().date().isoformat()
    today_date = (
        today if isinstance(today, date) else date.fromisoformat(str(today)[:10])
    )
    target_label = (
        label or getattr(settings, "GMAIL_NEWSLETTER_LABEL", "Newsletters")
    ).strip()

    sync_stats = {"checked": False, "created": 0, "updated": 0, "skipped_cached": 0}
    if sync_gmail:
        sync_stats = morning.sync_newsletter_cache(
            label=target_label,
            since_days=since_days,
            unseen_only=unseen_only,
            limit=limit,
            refresh_existing=refresh_cache,
        )

    cached_rows = morning._cached_emails_as_dicts(target_label, since_days, limit)
    if not cached_rows:
        if sync_gmail and not sync_stats.get("checked"):
            return {"status": "skipped", "reason": "gmail_not_configured"}
        return {"status": "empty", "fetched": 0, "sync": sync_stats}

    candidates = morning.prepare_candidates(cached_rows, exclude_date=today_date)
    if not candidates:
        return {
            "status": "empty",
            "fetched": len(cached_rows),
            "sync": sync_stats,
        }

    jev_key = os.environ.get("JEV_API_KEY", "").strip()
    jev_used = False
    jev_called = 0
    if use_jev and jev_key:
        jev_used = True
        for c in candidates:
            if c.already_scored and not rescore:
                continue
            try:
                morning.score_candidate_with_jev(c, jev_key)
                jev_called += 1
            except morning.DigestPipelineError as exc:
                morning.logger.warning(
                    "Jev scoring failed for '%s': %s", c.subject, exc
                )

    selected, runner_ups = morning.select_candidates_with_runner_ups(
        candidates,
        min_signal=min_signal if jev_used else 0.0,
        max_items=max_items,
    )
    if not selected:
        return {
            "status": "filtered_all",
            "fetched": len(candidates),
            "jev_used": jev_used,
            "jev_called": jev_called,
            "sync": sync_stats,
        }

    # Unwrap click-tracker redirects (e.g. substack.com/redirect?j=...) to clean canonical URLs
    morning.resolve_candidate_links([*selected, *runner_ups])

    record_findings(
        {
            "kind": "newsletter",
            "identifier": sha256(str(c.id).encode()).hexdigest(),
            "url": morning.clean_public_url(c.canonical_url or c.post_url or ""),
            "title": c.subject,
            "score": c.score,
            "selected": c in selected,
            "evidence": {
                "email_pk": c.email_pk,
                "date": str(c.date),
                "section": c.section,
                "jev_model": c.jev_model,
                "novelty": c.p_novelty,
                "signal": c.p_signal,
            },
        }
        for c in [*selected, *runner_ups]
    )
    # Fetch live market snapshot unless explicitly disabled or running inside Django unit tests
    should_fetch_markets = (
        include_markets if include_markets is not None else ("test" not in sys.argv)
    )
    tickers, ticker_label = (
        morning.fetch_market_snapshot() if should_fetch_markets else ([], "")
    )

    synthesized = morning.synthesize_with_openai(selected, today, model=model)
    sections_payload = list(synthesized.get("sections") or [])
    through_line = (synthesized.get("through_line") or "").strip()
    edition_headline = (synthesized.get("title") or "").strip()
    edition_number = morning.next_edition_number(
        morning.DEFAULT_SERIES_SLUG, today_date
    )
    also_in_inbox = morning._build_also_in_inbox(runner_ups)

    summary = {
        "status": "dry_run" if dry_run else "submitted",
        "date": today,
        "edition_number": edition_number,
        "edition_headline": edition_headline,
        "sync": sync_stats,
        "cached_emails": len(cached_rows),
        "candidates": len(candidates),
        "selected": len(selected),
        "runner_ups": len(runner_ups),
        "tickers": len(tickers),
        "jev_used": jev_used,
        "jev_called": jev_called,
        "selected_scores": [
            {
                "sender": c.sender,
                "subject": c.subject,
                "section": morning.SECTION_LABELS.get(c.section, c.section),
                "depth": c.depth,
                "is_lead": c.is_lead,
                "p_signal": round(c.p_signal, 2),
                "p_novelty": round(c.p_novelty, 2),
                "score": round(c.score, 2),
            }
            for c in selected
        ],
        "payload": synthesized,
    }
    if dry_run:
        return summary

    edition_title = morning.format_digest_title(today)
    digest, created = submit_digest(
        series=morning.DEFAULT_SERIES_SLUG,
        title=edition_title,
        digest_date=today,
        edition_headline=edition_headline,
        edition_number=edition_number,
        lede=synthesized.get("lede", ""),
        tickers=tickers,
        ticker_label=ticker_label,
        top_stories=synthesized.get("top_stories") or [],
        tags=synthesized.get("tags") or [],
        sections=sections_payload,
        through_line=through_line,
        also_in_inbox=also_in_inbox,
        meta={
            "triaged_count": len(candidates),
            "cached_count": len(cached_rows),
            "selected_count": len(selected),
            "model": (
                model
                or os.environ.get("OPENAI_DIGEST_MODEL", morning.DEFAULT_OPENAI_MODEL)
            ).strip(),
        },
        source="gmail",
        strict=True,
    )
    selected_pks = [c.email_pk for c in selected if c.email_pk]
    if selected_pks:
        NewsletterEmail.objects.filter(pk__in=selected_pks).update(
            used_in_digest=digest
        )

    summary["revision_id"] = digest.submitted_revision.pk
    summary["revision_state"] = digest.submitted_revision.state
    summary["digest_id"] = digest.pk
    summary["digest_status"] = digest.status
    summary["created"] = created
    return summary
