import json

from django.core.management.base import BaseCommand
from django.utils import timezone

from blog.intake import (
    DEFAULT_SERIES_SLUG,
    fetch_newsletters_from_gmail,
    submit_digest,
)
from blog.morning_digest import sync_newsletter_cache


class Command(BaseCommand):
    help = (
        "Read newsletters from a dedicated Gmail label (GMAIL_NEWSLETTER_LABEL). "
        "Outputs clean JSON by default, or pass --submit to create a Morning Digest draft."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--label",
            default=None,
            help="Override GMAIL_NEWSLETTER_LABEL (default: 'Newsletters').",
        )
        parser.add_argument(
            "--days",
            type=int,
            default=2,
            help="Look back this many days (default: 2).",
        )
        parser.add_argument(
            "--unseen",
            action="store_true",
            help="Only read unread newsletters.",
        )
        parser.add_argument(
            "--limit",
            type=int,
            default=20,
            help="Maximum number of newsletters to read (default: 20).",
        )
        parser.add_argument(
            "--submit",
            action="store_true",
            help="Compile fetched newsletters into a Morning Digest draft.",
        )

        parser.add_argument(
            "--cache",
            action="store_true",
            help="Store new newsletters for the digest jobs and print only counts.",
        )

    def handle(self, *args, **options):
        if options["cache"]:
            stats = sync_newsletter_cache(
                label=options["label"],
                since_days=options["days"],
                unseen_only=options["unseen"],
                limit=options["limit"],
            )
            if not stats["checked"]:
                self.stderr.write(
                    "Skipped: GMAIL_USER / GMAIL_APP_PASSWORD not configured."
                )
                return
            self.stdout.write(
                f"Newsletters cached: {stats['created']} new, "
                f"{stats['skipped_cached']} already stored"
            )
            return

        result = fetch_newsletters_from_gmail(
            label=options["label"],
            since_days=options["days"],
            unseen_only=options["unseen"],
            limit=options["limit"],
        )
        if not result.get("checked"):
            self.stderr.write(
                "Skipped: GMAIL_USER / GMAIL_APP_PASSWORD not configured."
            )
            return

        if options["submit"]:
            items = []
            for nl in result["newsletters"]:
                summary = nl["body"][:500].strip()
                if len(nl["body"]) > 500:
                    summary = summary.rsplit(" ", 1)[0] + "…"
                item = {
                    "title": f"{nl['sender']}: {nl['subject']}"[:160],
                    "summary": summary or nl["subject"],
                }
                if nl["links"]:
                    item["url"] = nl["links"][0]
                items.append(item)
            if not items:
                self.stdout.write("No newsletters found to submit.")
                return
            today = timezone.now().date().isoformat()
            digest, created = submit_digest(
                series=DEFAULT_SERIES_SLUG,
                title=f"Morning Digest — {today}",
                digest_date=today,
                lede=f"Curated signals from {len(items)} newsletters in '{result['label']}'.",
                sections=[{"heading": "From the Inbox", "items": items}],
                source="gmail",
            )
            self.stdout.write(
                self.style.SUCCESS(
                    f"Morning Digest {'created' if created else 'updated'} "
                    f"(id={digest.pk}, status={digest.status}, items={len(items)})"
                )
            )
            return

        self.stdout.write(json.dumps(result, indent=2, ensure_ascii=False))
