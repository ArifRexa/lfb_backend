"""
Pull past Fireflies meetings into FirefliesMeeting (opt-in historical backfill).

Isolated from the live webhook intake pipeline. Does not enqueue extraction
or intake badges. Skips IDs already in the DB unless --force is passed.

Usage:
    uv run python manage.py pull_fireflies_meetings --dry-run
    uv run python manage.py pull_fireflies_meetings --from-date 2025-01-01 --limit 50
    uv run python manage.py pull_fireflies_meetings --from-date 2025-01-01 --to-date 2025-06-30 --force
"""

from __future__ import annotations

from datetime import date, datetime

from django.core.management.base import BaseCommand, CommandError


def _parse_date(value: str) -> date:
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError as exc:
        raise CommandError(
            f"Invalid date '{value}'. Use YYYY-MM-DD (e.g. 2025-01-01)."
        ) from exc


class Command(BaseCommand):
    help = (
        "Pull past Fireflies transcripts into FirefliesMeeting "
        "(no webhook intake / extraction side effects)."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--from-date",
            type=str,
            default=None,
            help="Only transcripts on/after this date (YYYY-MM-DD, UTC).",
        )
        parser.add_argument(
            "--to-date",
            type=str,
            default=None,
            help="Only transcripts on/before this date (YYYY-MM-DD, UTC).",
        )
        parser.add_argument(
            "--limit",
            type=int,
            default=200,
            help="Max transcripts to list/pull (default: 200).",
        )
        parser.add_argument(
            "--skip",
            type=int,
            default=0,
            help="Offset into Fireflies transcript list (default: 0).",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="List candidates only; do not fetch full transcripts or write DB.",
        )
        parser.add_argument(
            "--force",
            action="store_true",
            help="Re-fetch and update meetings that already exist locally.",
        )
        parser.add_argument(
            "--sleep",
            type=float,
            default=0.25,
            help="Seconds between full transcript fetches (default: 0.25).",
        )

    def handle(self, *args, **options):
        from integration.services.fireflies_backfill import pull_past_meetings
        from integration.services.fireflies_service import FirefliesService

        from_date = (
            _parse_date(options["from_date"]) if options["from_date"] else None
        )
        to_date = _parse_date(options["to_date"]) if options["to_date"] else None

        if from_date and to_date and from_date > to_date:
            raise CommandError("--from-date must be on or before --to-date")

        limit = options["limit"]
        if limit < 1:
            raise CommandError("--limit must be >= 1")

        if not FirefliesService.get_api_key():
            raise CommandError("FIREFLIES_API_KEY is not configured")

        dry_run = options["dry_run"]
        force = options["force"]

        self.stdout.write("\n" + "=" * 60)
        self.stdout.write(self.style.MIGRATE_HEADING("Fireflies Past Meetings Pull"))
        self.stdout.write("=" * 60)
        self.stdout.write(
            f"from={from_date or '*'} to={to_date or '*'} "
            f"limit={limit} skip={options['skip']} "
            f"dry_run={dry_run} force={force}\n"
        )

        result = pull_past_meetings(
            from_date=from_date,
            to_date=to_date,
            limit=limit,
            skip=options["skip"],
            skip_existing=not force,
            force=force,
            dry_run=dry_run,
            sleep_seconds=options["sleep"],
        )

        self.stdout.write(f"Listed from Fireflies: {result.listed}")
        self.stdout.write(f"Skipped existing:      {result.skipped_existing}")
        if dry_run:
            self.stdout.write(
                self.style.WARNING(
                    f"Dry-run would fetch:   {len(result.dry_run_ids)}"
                )
            )
            for fid in result.dry_run_ids[:50]:
                self.stdout.write(f"  - {fid}")
            if len(result.dry_run_ids) > 50:
                self.stdout.write(f"  ... and {len(result.dry_run_ids) - 50} more")
        else:
            self.stdout.write(f"Created:               {result.created}")
            self.stdout.write(f"Updated:               {result.updated}")
            self.stdout.write(f"Failed:                {result.failed}")

        if result.errors:
            self.stdout.write(self.style.ERROR("\nErrors:"))
            for err in result.errors[:20]:
                self.stderr.write(f"  - {err}")
            if len(result.errors) > 20:
                self.stderr.write(f"  ... and {len(result.errors) - 20} more")

        if result.errors and not dry_run and result.failed == result.listed:
            raise CommandError("Backfill failed for all listed meetings")

        self.stdout.write(self.style.SUCCESS("\nDone."))
