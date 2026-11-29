import json

from django.core.management.base import BaseCommand, CommandError

from blog.morning_digest import DigestPipelineError, run_morning_digest_pipeline


class Command(BaseCommand):
    help = (
        "Cache new Gmail newsletters once, triage full content with Jev across "
        "AI/Finance/Politics/Self-help/Science, and synthesize Morning Digest with OpenAI."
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
            help="Look back this many days in Gmail/cache (default: 1).",
        )
        parser.add_argument(
            "--unseen",
            action="store_true",
            help="Only sync unread newsletters from Gmail.",
        )
        parser.add_argument(
            "--max-items",
            type=int,
            default=9,
            help="Maximum stories to include in the Morning Digest (default: 9).",
        )
        parser.add_argument(
            "--no-markets",
            action="store_true",
            help="Skip live market snapshot ticker fetch.",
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
            "--rescore",
            action="store_true",
            help="Re-score cached emails with Jev even if already scored.",
        )
        parser.add_argument(
            "--no-sync",
            action="store_true",
            help="Use already-cached NewsletterEmail rows without hitting Gmail.",
        )
        parser.add_argument(
            "--refresh-cache",
            action="store_true",
            help="Refresh post_url and links on already-cached emails from Gmail (keeps Jev scores).",
        )
        parser.add_argument(
            "--model",
            default=None,
            help="Override OpenAI model (default: gpt-6-luna or OPENAI_DIGEST_MODEL).",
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
                rescore=options["rescore"],
                sync_gmail=not options["no_sync"],
                refresh_cache=options["refresh_cache"],
                include_markets=not options["no_markets"],
                dry_run=options["dry_run"],
                model=options["model"],
            )
        except DigestPipelineError as exc:
            raise CommandError(str(exc)) from exc

        if options["dry_run"] or result["status"] not in ("submitted",):
            self.stdout.write(json.dumps(result, indent=2, ensure_ascii=False))
            return

        for row in result.get("selected_scores") or []:
            self.stdout.write(
                f"  [{row['section']:10s}] sig={row['p_signal']:.2f} "
                f"nov={row['p_novelty']:.2f} ({row['depth']:7s}) "
                f"{row['sender'][:22]}: {row['subject'][:60]}"
            )
        sync = result.get("sync") or {}
        self.stdout.write(
            self.style.SUCCESS(
                f"Morning Digest {'created' if result['created'] else 'updated'} "
                f"(id={result['digest_id']}, edition={result.get('edition_number')}, "
                f"status={result['digest_status']}, "
                f"new_emails={sync.get('created', 0)}, cached_skipped={sync.get('skipped_cached', 0)}, "
                f"selected={result['selected']}/{result['candidates']}, "
                f"runner_ups={result.get('runner_ups', 0)}, tickers={result.get('tickers', 0)}, "
                f"jev_calls={result['jev_called']})"
            )
        )
        if result.get("edition_headline"):
            self.stdout.write(f"Headline: {result['edition_headline']}")
