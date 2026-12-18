"""Record pipeline execution without persisting credentials, prompts or inbox bodies."""

from contextvars import ContextVar
from functools import wraps
from inspect import signature

from django.db import transaction
from django.utils import timezone

from .models import ResearchFinding, ResearchRun, ResearchSource

_current = ContextVar("research_run", default=None)
SAFE_OPTIONS = {
    "since_days",
    "limit",
    "max_items",
    "min_stars",
    "min_signal",
    "use_jev",
    "use_llm",
    "model",
    "digest_date",
    "rescore",
    "sync_gmail",
    "include_markets",
    "use_watchlist",
    "use_newsletters",
    "use_rss",
    "use_readwise",
    "use_hackernews",
    "use_pubmed",
    "use_trials",
    "replay",
    "unseen_only",
    "refresh_cache",
}


def tracked(pipeline):
    def decorate(fn):
        @wraps(fn)
        def execute(**kwargs):
            params = signature(fn).bind(**kwargs)
            params.apply_defaults()
            options = {k: v for k, v in params.arguments.items() if k in SAFE_OPTIONS}
            if options.get("digest_date") is not None:
                options["digest_date"] = str(options["digest_date"])
            run = (
                None
                if kwargs.get("dry_run")
                else ResearchRun.objects.create(pipeline=pipeline, options=options)
            )
            token = _current.set(run)
            try:
                result = fn(**kwargs)
                if run:
                    run.status = result["status"]
                    for k in (
                        "date",
                        "model",
                        "scanned",
                        "candidates",
                        "selected",
                        "fetched",
                        "jev_called",
                        "fallback_mode",
                        "digest_id",
                        "digest_status",
                        "reason",
                    ):
                        if k in result:
                            run.metrics[k] = (
                                str(result[k]) if k == "date" else result[k]
                            )
                    result["run_id"] = run.pk
                return result
            except Exception as exc:
                if run:
                    run.status = "failed"
                    run.error_type = type(exc).__name__
                raise
            finally:
                _current.reset(token)
                if run:
                    run.finished_at = timezone.now()
                    run.save()

        return execute

    return decorate


def current_run():
    return _current.get()


def record_usage(response, model):
    run = current_run()
    if not run or not isinstance(response, dict):
        return
    run.metrics["model"] = model
    usage = response.get("usage")
    if not isinstance(usage, dict):
        return
    for name in ("prompt_tokens", "completion_tokens", "total_tokens"):
        count = usage.get(name)
        if isinstance(count, int):
            run.metrics[name] = run.metrics.get(name, 0) + count
    # A missing price is unknown, never a fabricated zero.
    if isinstance(usage.get("cost"), (float, int)) and usage["cost"] >= 0:
        from decimal import Decimal

        run.cost_usd = (run.cost_usd or 0) + Decimal(str(usage["cost"]))


@transaction.atomic
def record_findings(rows):
    run = current_run()
    if not run:
        return
    for row in rows:
        title, url = row["title"], row.get("url", "")[:2048]
        source, _ = ResearchSource.objects.update_or_create(
            kind=row["kind"],
            identifier=row["identifier"],
            defaults={"title": title, "url": url},
        )
        ResearchFinding.objects.update_or_create(
            run=run,
            source=source,
            defaults={
                "title": title,
                "url": url,
                "evidence": row["evidence"],
                "score": row.get("score", 0),
                "selected": row.get("selected", True),
            },
        )
