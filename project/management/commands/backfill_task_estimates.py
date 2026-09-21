"""
Management command: backfill_task_estimates: Throttle

For active tasks with null estimated_hours:
  1. infer task_type (if null) via infer_task_type()
  2. infer complexity (if null) via infer_complexity()
  3. estimate hours via estimate_task_hours()
  4. bulk_update

Reuses apply_estimation_fields() from ai_agents.services.estimation.

Usage:
    python manage.py backfill_task_estimates
    python manage.py backfill_task_estimates --dry-run
    python manage.py backfill_task_estimates --limit 100
"""

from __future__ import annotations

from django.core.management.base import BaseCommand
from django.db import transaction

from ai_agents.services.estimation import apply_estimation_fields
from project.constants import TaskStatusChoices
from project.models import Task

ACTIVE_STATUSES = [
    TaskStatusChoices.PENDING,
    TaskStatusChoices.IN_PROGRESS,
    TaskStatusChoices.BLOCKED,
    TaskStatusChoices.PAUSED,
    TaskStatusChoices.SUBMITTED,
    TaskStatusChoices.AWAITING_APPROVAL,
    TaskStatusChoices.REVIEW,
    TaskStatusChoices.REVISIONS_REQUIRED,
]


class Command(BaseCommand):
    help = (
        "Backfill estimated_hours / task_type / complexity on active tasks "
        "that are missing estimates."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--dry-run",
            action="store_true",
            default=False,
            help="Print what would change without writing.",
        )
        parser.add_argument(
            "--limit",
            type=int,
            default=0,
            help="Max tasks to update (0 = no limit).",
        )
        parser.add_argument(
            "--force-type",
            action="store_true",
            default=False,
            help="Re-infer task_type even when already set.",
        )
        parser.add_argument(
            "--force-complexity",
            action="store_true",
            default=False,
            help="Re-infer complexity even when already set.",
        )

    def handle(self, *args, **options):
        dry_run: bool = options["dry_run"]
        limit: int = options["limit"]
        force_type: bool = options["force_type"]
        force_complexity: bool = options["force_complexity"]

        if dry_run:
            self.stdout.write(
                self.style.WARNING("DRY RUN — no changes will be saved.\n")
            )

        qs = (
            Task.objects.filter(
                status__in=ACTIVE_STATUSES,
                estimated_hours__isnull=True,
                parent_version__isnull=True,
            )
            .select_related("project", "project__client", "assignee")
            .order_by("id")
        )
        if limit > 0:
            qs = qs[:limit]

        tasks = list(qs)
        if not tasks:
            self.stdout.write(self.style.WARNING("No tasks need estimate backfill."))
            return

        updated: list[Task] = []
        samples: list[str] = []

        for task in tasks:
            if force_type:
                task.task_type = None
            if force_complexity:
                task.complexity = None

            apply_estimation_fields(task)
            if task.estimated_hours is None:
                continue

            updated.append(task)
            if len(samples) < 15:
                samples.append(
                    f"  #{task.pk} {(task.name or '')[:50]!r} → "
                    f"type={task.task_type or '-'} "
                    f"complexity={task.complexity or '-'} "
                    f"hours={task.estimated_hours}"
                )

        self.stdout.write(self.style.SUCCESS(f"Prepared {len(updated)} task(s):"))
        for line in samples:
            self.stdout.write(line)
        if len(updated) > len(samples):
            self.stdout.write(f"  … and {len(updated) - len(samples)} more")

        if dry_run:
            self.stdout.write(
                self.style.WARNING(
                    f"\n[DRY RUN] Would update {len(updated)} task(s). No changes saved."
                )
            )
            return

        with transaction.atomic():
            Task.objects.bulk_update(
                updated,
                ["task_type", "complexity", "estimated_hours"],
                batch_size=500,
            )

        self.stdout.write(
            self.style.SUCCESS(f"\nUpdated {len(updated)} task(s) successfully.")
        )
