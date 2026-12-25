import json

from django.core.management.base import BaseCommand, CommandError

from blog.intake import IntakeError
from blog.github_roundup import (
    GITHUB_SERIES_NAME,
    MAX_DAYS,
    MAX_ITEMS,
    GitHubRoundupError,
    run_github_roundup_pipeline,
    validate_pipeline_options,
)


class Command(BaseCommand):
    help = (
        "Discover weekly open-source changes and overlooked projects, enforce "
        "substance/relevance eligibility, optionally triage with Jev, and synthesize "
        "a review draft for GitHub AI Trending."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--days",
            type=int,
            default=7,
            help=f"Look back this many days on GitHub (1-{MAX_DAYS}, default: 7).",
        )
        parser.add_argument(
            "--max-items",
            type=int,
            default=10,
            help=f"Maximum repositories to feature in the roundup (1-{MAX_ITEMS}, default: 10).",
        )
        parser.add_argument(
            "--min-stars",
            type=int,
            default=0,
            help="Minimum GitHub stars threshold for search discovery (>= 0, default: 0).",
        )
        parser.add_argument(
            "--min-signal",
            type=float,
            default=0.60,
            help="Minimum Jev P(signal) threshold in [0.0, 1.0] when Jev is enabled (default: 0.60).",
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
            help="Override OpenAI model (default: gpt-6-luna or OPENAI_DIGEST_MODEL).",
        )
        parser.add_argument(
            "--date",
            default=None,
            help="Override edition date in YYYY-MM-DD format (default: today UTC).",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Print ranked repositories and validated JSON without writing to the database.",
        )
        parser.add_argument(
            "--require-edition",
            action="store_true",
            help="Scheduler mode: exit non-zero if no edition is produced (empty or filtered_all).",
        )
        parser.add_argument(
            "--require-token",
            action="store_true",
            help="Fail fast before network calls if GITHUB_TOKEN is not set.",
        )

    def handle(self, *args, **options):
        try:
            validate_pipeline_options(
                since_days=options["days"],
                max_items=options["max_items"],
                min_stars=options["min_stars"],
                min_signal=options["min_signal"],
                digest_date=options["date"],
            )
            result = run_github_roundup_pipeline(
                since_days=options["days"],
                max_items=options["max_items"],
                min_stars=options["min_stars"],
                min_signal=options["min_signal"],
                use_jev=not options["skip_jev"],
                use_llm=not options["no_llm"],
                model=options["model"],
                digest_date=options["date"],
                dry_run=options["dry_run"],
                require_token=options["require_token"],
            )
        except (GitHubRoundupError, IntakeError, ValueError) as exc:
            raise CommandError(str(exc)) from exc

        status = result.get("status")
        if options["require_edition"] and (
            status not in ("submitted", "dry_run")
            or int(result.get("selected") or 0) < 1
        ):
            reason = result.get("reason") or status or "no_edition"
            raise CommandError(
                f"{GITHUB_SERIES_NAME} produced no edition for {result.get('date')} "
                f"(status={status}, reason={reason}, scanned={result.get('scanned', 0)})"
            )

        if options["dry_run"] or status != "submitted":
            self.stdout.write(json.dumps(result, indent=2, ensure_ascii=False))
            return

        for row in result.get("selected_repos") or []:
            self.stdout.write(
                f"  [{row['section']:28s}] +{row['stars_gained']:6d} "
                f"(\u2605{row['stars']}) newsletters={row['newsletters']} "
                f"discussions={row['discussions']} score={row['score']:.0f} "
                f"({row['depth']:7s}) {row['full_name']}"
            )
        mode_note = (
            f"fallback({result.get('fallback_reason')})"
            if result.get("fallback_mode")
            else result.get("model")
        )
        self.stdout.write(
            self.style.SUCCESS(
                f"{GITHUB_SERIES_NAME} {'created' if result['created'] else 'updated'} "
                f"(id={result['digest_id']}, edition={result.get('edition_number')}, "
                f"status={result['digest_status']}, revision={result['revision_state']}, "
                f"scanned={result['scanned']}, watchlist={result.get('watchlist_hits', 0)}, "
                f"memory_skipped={result['memory_skipped']}, "
                f"selected={result['selected']}/{result['candidates']}, "
                f"runner_ups={result.get('runner_ups', 0)}, "
                f"jev_calls={result['jev_called']}, mode={mode_note})"
            )
        )
        if result.get("edition_headline"):
            self.stdout.write(f"Headline: {result['edition_headline']}")
        for warn in result.get("warnings") or []:
            self.stdout.write(self.style.WARNING(f"Warning: {warn}"))
