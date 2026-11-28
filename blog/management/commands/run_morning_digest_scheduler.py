"""Daily resilient scheduler for the Morning Digest pipeline (worker-only)."""

import os
import signal
import threading
from datetime import datetime, timedelta, timezone as dt_timezone

from django.core.management.base import BaseCommand
from django.db import close_old_connections
from django.utils import timezone

from blog.intake import DEFAULT_SERIES_SLUG
from blog.models import Digest
from blog.morning_digest import DigestPipelineError, run_morning_digest_pipeline

RETRY_DELAYS = (300, 900, 1800)


def _seconds_until_next_run(target_hour_utc):
    now = datetime.now(dt_timezone.utc)
    next_run = now.replace(hour=target_hour_utc, minute=0, second=0, microsecond=0)
    if next_run <= now:
        next_run += timedelta(days=1)
    return max(60, int((next_run - now).total_seconds()))


class Command(BaseCommand):
    help = "Run generate_morning_digest reliably once per day at MORNING_DIGEST_HOUR_UTC (default 14:00 UTC)."

    def handle(self, *args, **options):
        stop = threading.Event()
        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, lambda *_: stop.set())

        target_hour = int(os.environ.get("MORNING_DIGEST_HOUR_UTC", "14")) % 24
        retry_idx = 0

        while not stop.is_set():
            close_old_connections()
            today = timezone.localdate()
            now_utc = datetime.now(dt_timezone.utc)
            already_exists = Digest.objects.filter(
                series__slug=DEFAULT_SERIES_SLUG, digest_date=today
            ).exists()

            if not already_exists and now_utc.hour >= target_hour:
                try:
                    result = run_morning_digest_pipeline(since_days=1)
                    self.stdout.write(
                        f"[morning-digest] {today}: status={result.get('status')} "
                        f"selected={result.get('selected', 0)}"
                    )
                    retry_idx = 0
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
            wait = _seconds_until_next_run(target_hour)
            if stop.wait(wait):
                break
