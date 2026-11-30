"""Daily resilient scheduler for the Morning Digest pipeline (worker-only)."""

import math
import os
import signal
import threading
from datetime import datetime, timedelta, timezone as dt_timezone

from django.core.management.base import BaseCommand
from django.db import close_old_connections

from blog.intake import DEFAULT_SERIES_SLUG
from blog.models import Digest
from blog.morning_digest import DigestPipelineError, run_morning_digest_pipeline

RETRY_DELAYS = (300, 900, 1800)
MAX_SLEEP_SECONDS = (
    1800  # Re-check at least every 30 min (immune to clock drift/VM pauses)
)


def _seconds_until_next_run(target_hour_utc, *, now=None, already_exists=True):
    """
    Compute seconds to sleep until the next check.

    Always aims 5 seconds *past* target_hour:00:00 and rounds UP so we never wake up
    at (target_hour - 1):59:59.xxx, skip the run, cross the hour on a DB query, and
    accidentally sleep an entire extra 24 hours.
    """
    now = now or datetime.now(dt_timezone.utc)
    if not already_exists and now.hour >= target_hour_utc:
        return 60
    next_run = now.replace(hour=target_hour_utc, minute=0, second=5, microsecond=0)
    if next_run <= now or (already_exists and now.hour >= target_hour_utc):
        next_run += timedelta(days=1)
    secs = math.ceil((next_run - now).total_seconds()) + 1
    return max(5, min(MAX_SLEEP_SECONDS, secs))


class Command(BaseCommand):
    help = "Run generate_morning_digest reliably once per day at MORNING_DIGEST_HOUR_UTC (default 14:00 UTC)."

    def handle(self, *args, **options):
        stop = threading.Event()
        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, lambda *_: stop.set())

        target_hour = int(os.environ.get("MORNING_DIGEST_HOUR_UTC", "14")) % 24
        retry_idx = 0
        self.stdout.write(
            f"[morning-digest] scheduler started (target={target_hour:02d}:00 UTC)"
        )

        while not stop.is_set():
            close_old_connections()
            now_utc = datetime.now(dt_timezone.utc)
            today = now_utc.date()
            already_exists = Digest.objects.filter(
                series__slug=DEFAULT_SERIES_SLUG, digest_date=today
            ).exists()

            if not already_exists and now_utc.hour >= target_hour:
                try:
                    result = run_morning_digest_pipeline(
                        since_days=1, digest_date=today.isoformat()
                    )
                    self.stdout.write(
                        f"[morning-digest] {today}: status={result.get('status')} "
                        f"selected={result.get('selected', 0)} "
                        f"edition={result.get('edition_number')}"
                    )
                    retry_idx = 0
                    already_exists = result.get("status") == "submitted"
                except (DigestPipelineError, Exception) as exc:
                    delay = RETRY_DELAYS[min(retry_idx, len(RETRY_DELAYS) - 1)]
                    retry_idx += 1
                    self.stderr.write(
                        f"[morning-digest] failed ({type(exc).__name__}: {exc}); retrying in {delay}s"
                    )
                    close_old_connections()
                    if stop.wait(delay):
                        break
                    continue

            close_old_connections()
            wait = _seconds_until_next_run(target_hour, already_exists=already_exists)
            if stop.wait(wait):
                break
