from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from blog.digest_emails import (
    DigestEmailError,
    send_pending_digest_emails,
    send_test_email,
)


class Command(BaseCommand):
    help = "Email queued digests to subscribers (does nothing unless DIGEST_EMAILS_ENABLED)."

    def add_arguments(self, parser):
        parser.add_argument(
            "--test-to",
            metavar="EMAIL",
            help="Send only the latest digest to this one subscribed address, "
            "even while DIGEST_EMAILS_ENABLED is off.",
        )

    def handle(self, *args, **options):
        try:
            if options["test_to"]:
                digest = send_test_email(options["test_to"])
                self.stdout.write(f"Sent a test of '{digest.title}'")
                return
            if not settings.DIGEST_EMAILS_ENABLED:
                self.stdout.write("Digest emails are off (DIGEST_EMAILS_ENABLED).")
                return
            counts = send_pending_digest_emails()
        except DigestEmailError as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(
            f"{counts['sent']} sent, {counts['failed']} failed, "
            f"{counts['pending']} to retry"
        )
