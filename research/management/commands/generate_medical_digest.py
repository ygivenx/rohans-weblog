import json

from django.core.management.base import BaseCommand, CommandError

from blog.intake import IntakeError
from research.pipelines.medical_auto import (
    DEFAULT_DAYS,
    DEFAULT_MAX_ITEMS,
    DEFAULT_MIN_SIGNAL,
    MAX_DAYS,
    MAX_ITEMS,
    MEDICAL_SERIES_NAME,
    MedicalDigestError,
    run_medical_digest_pipeline,
    validate_medical_pipeline_options,
)


class Command(BaseCommand):
    help = (
        "Discover temporal signals across Readwise (reading, highlights, and bookmarked tweets), "
        "email newsletters, and AI/tech clinical stories on Hacker News; triage with Jev; "
        "and synthesize a high-depth AI in Healthcare & Clinical Research Workflows edition."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--days",
            type=int,
            default=DEFAULT_DAYS,
            help=f"Strict temporal lookback window in days (1-{MAX_DAYS}, default: {DEFAULT_DAYS}).",
        )
        parser.add_argument(
            "--max-items",
            type=int,
            default=DEFAULT_MAX_ITEMS,
            help=f"Maximum stories to feature (1-{MAX_ITEMS}, default: {DEFAULT_MAX_ITEMS}).",
        )
        parser.add_argument(
            "--min-signal",
            type=float,
            default=DEFAULT_MIN_SIGNAL,
            help=f"Minimum Jev P(high_depth_signal) threshold in [0.0, 1.0] (default: {DEFAULT_MIN_SIGNAL}).",
        )
        parser.add_argument(
            "--skip-newsletters",
            action="store_true",
            help="Skip scanning cached Gmail newsletters.",
        )
        parser.add_argument(
            "--no-sync-gmail",
            action="store_true",
            help="Use already-cached NewsletterEmail rows without syncing Gmail IMAP.",
        )
        parser.add_argument(
            "--include-rss",
            action="store_true",
            help="Opt in to NEJM, NEJM AI, and Eric Topol RSS feeds (off by default).",
        )
        parser.add_argument(
            "--skip-readwise",
            action="store_true",
            help="Skip Readwise bookmarked tweets and Reader documents.",
        )
        parser.add_argument(
            "--skip-hackernews",
            action="store_true",
            help="Skip HackerStack DB and Hacker News Algolia temporal search.",
        )
        parser.add_argument(
            "--include-pubmed",
            action="store_true",
            help="Opt in to PubMed automated workflow search (off by default).",
        )
        parser.add_argument(
            "--include-trials",
            action="store_true",
            help="Opt in to ClinicalTrials.gov automated search (off by default).",
        )
        parser.add_argument(
            "--skip-jev",
            action="store_true",
            help="Skip Jev System One triage even if JEV_API_KEY is set.",
        )
        parser.add_argument(
            "--no-llm",
            action="store_true",
            help="Use the deterministic fallback builder instead of OpenAI synthesis.",
        )
        parser.add_argument(
            "--model",
            default=None,
            help="Override OpenAI model (default: OPENAI_DIGEST_MODEL or gpt-6-luna).",
        )
        parser.add_argument(
            "--date",
            default=None,
            help="Override edition date in YYYY-MM-DD format (default: today UTC).",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Print ranked candidates and validated JSON without writing to the database.",
        )
        parser.add_argument(
            "--require-edition",
            action="store_true",
            help="Scheduler mode: exit non-zero if no edition is produced.",
        )

    def handle(self, *args, **options):
        try:
            validate_medical_pipeline_options(
                since_days=options["days"],
                max_items=options["max_items"],
                min_signal=options["min_signal"],
                digest_date=options["date"],
            )
            result = run_medical_digest_pipeline(
                since_days=options["days"],
                max_items=options["max_items"],
                min_signal=options["min_signal"],
                use_newsletters=not options["skip_newsletters"],
                sync_gmail=not options["no_sync_gmail"],
                use_rss=options["include_rss"],
                use_readwise=not options["skip_readwise"],
                use_hackernews=not options["skip_hackernews"],
                use_pubmed=options["include_pubmed"],
                use_trials=options["include_trials"],
                use_jev=not options["skip_jev"],
                use_llm=not options["no_llm"],
                model=options["model"],
                digest_date=options["date"],
                dry_run=options["dry_run"],
            )
        except (MedicalDigestError, IntakeError, ValueError) as exc:
            raise CommandError(str(exc)) from exc

        status = result.get("status")
        if options["require_edition"] and (
            status not in ("submitted", "dry_run")
            or int(result.get("selected") or 0) < 1
        ):
            reason = result.get("reason") or status or "no_edition"
            raise CommandError(
                f"{MEDICAL_SERIES_NAME} produced no edition for {result.get('date')} "
                f"(status={status}, reason={reason}, scanned={result.get('scanned', 0)})"
            )

        if options["dry_run"] or status != "submitted":
            self.stdout.write(json.dumps(result, indent=2, ensure_ascii=False))
            return

        for row in result.get("selected_studies") or []:
            self.stdout.write(
                f"  [{row['track']:36s}] score={row['score']:.2f} "
                f"({row['observed_date'] or 'dated'}) {row['title'][:85]}"
            )
        mode_note = (
            f"fallback({result.get('fallback_reason')})"
            if result.get("fallback_mode")
            else result.get("model")
        )
        self.stdout.write(
            self.style.SUCCESS(
                f"{MEDICAL_SERIES_NAME} {'created' if result['created'] else 'updated'} "
                f"(id={result['digest_id']}, edition={result.get('edition_number')}, "
                f"status={result['digest_status']}, revision={result['revision_state']}, "
                f"scanned={result['scanned']}, memory_skipped={result['memory_skipped']}, "
                f"selected={result['selected']}/{result['candidates']}, "
                f"runner_ups={result.get('runner_ups', 0)}, "
                f"jev_calls={result['jev_called']}, mode={mode_note})"
            )
        )
        if result.get("edition_headline"):
            self.stdout.write(f"Headline: {result['edition_headline']}")
        for warn in result.get("warnings") or []:
            self.stdout.write(self.style.WARNING(f"Warning: {warn}"))
