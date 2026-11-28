import json

from django.core.management.base import BaseCommand, CommandError

from blog.morning_digest import DigestPipelineError, run_morning_digest_pipeline


class Command(BaseCommand):
    help = (
        "Generate a Morning Digest from Gmail-labeled newsletters using Jev triage "
        "and OpenAI Structured Outputs."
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
            default=1,
            help="Look back this many days in Gmail (default: 1).",
        )
        parser.add_argument(
            "--unseen",
            action="store_true",
            help="Only read unread newsletters.",
        )
        parser.add_argument(
            "--max-items",
            type=int,
            default=8,
            help="Maximum stories to include in the Morning Digest (default: 8).",
        )
        parser.add_argument(
            "--min-signal",
            type=float,
            default=0.65,
            help="Minimum Jev P(signal) threshold (default: 0.65).",
        )
        parser.add_argument(
            "--skip-jev",
            action="store_true",
            help="Skip Jev scoring even if JEV_API_KEY is set.",
        )
        parser.add_argument(
            "--model",
            default=None,
            help="Override OpenAI model (default: gpt-4o-mini or OPENAI_DIGEST_MODEL).",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Print Jev scores and synthesized JSON without saving to the database.",
        )

    def handle(self, *args, **options):
        try:
            result = run_morning_digest_pipeline(
                label=options["label"],
                since_days=options["days"],
                unseen_only=options["unseen"],
                min_signal=options["min_signal"],
                max_items=options["max_items"],
                use_jev=not options["skip_jev"],
                dry_run=options["dry_run"],
                model=options["model"],
            )
        except DigestPipelineError as exc:
            raise CommandError(str(exc)) from exc

        if options["dry_run"] or result["status"] not in ("submitted",):
            self.stdout.write(json.dumps(result, indent=2, ensure_ascii=False))
            return

        self.stdout.write(
            self.style.SUCCESS(
                f"Morning Digest {'created' if result['created'] else 'updated'} "
                f"(id={result['digest_id']}, status={result['digest_status']}, "
                f"selected={result['selected']}/{result['candidates']}, "
                f"jev={'on' if result['jev_used'] else 'off'})"
            )
        )
