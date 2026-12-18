import json
from pathlib import Path
from django.core.management.base import BaseCommand, CommandError
from research.pipelines.medical import collect_sources, stage_medical


class Command(BaseCommand):
    help = "Collect public medical citations or submit a curated edition for review."

    def add_arguments(self, parser):
        mode = parser.add_mutually_exclusive_group(required=True)
        mode.add_argument("--collect", nargs="+", metavar="PMID_OR_NCT")
        mode.add_argument("--draft", type=Path, metavar="EDITION.json")
        parser.add_argument(
            "--triage",
            action="store_true",
            help="Ask Jev for reading suggestions using only public study titles during collection",
        )
        parser.add_argument(
            "--from-run", type=int, help="Source collection run ID for a draft"
        )
        parser.add_argument(
            "--dry-run", action="store_true", help="Validate without writing data"
        )

    def handle(self, *args, **options):
        try:
            if options["collect"]:
                if options["from_run"] is not None:
                    raise CommandError("--from-run only applies to --draft")
                result = collect_sources(
                    identifiers=options["collect"],
                    dry_run=options["dry_run"],
                    use_jev=options["triage"],
                )
            else:
                if options["triage"]:
                    raise CommandError("--triage only applies to --collect")
                if not options["from_run"]:
                    raise CommandError("Specify --from-run for the collected citations")
                bundle = json.loads(options["draft"].read_text(encoding="utf-8"))
                result = stage_medical(
                    replay=options["from_run"],
                    bundle=bundle,
                    dry_run=options["dry_run"],
                )
        except (ValueError, OSError, TimeoutError) as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(json.dumps(result, ensure_ascii=False))
