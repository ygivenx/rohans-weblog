import json
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from research.github_trending import stage_edited_issue


class Command(BaseCommand):
    help = (
        "Stage a curated GitHub Trending issue for review, preserving the live edition."
    )

    def add_arguments(self, parser):
        parser.add_argument("file", type=Path)
        parser.add_argument("--dry-run", action="store_true")

    def handle(self, *args, **options):
        try:
            result = stage_edited_issue(
                json.loads(options["file"].read_text(encoding="utf-8")),
                dry_run=options["dry_run"],
            )
        except (KeyError, ValueError, TypeError, OSError) as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(json.dumps(result, ensure_ascii=False))
