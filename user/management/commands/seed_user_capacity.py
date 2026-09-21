"""
Management command: seed_user_capacity

Sets initial weekly_capacity_hours and non_scout_weekly_hours values on
all team (non-client) users.

Defaults (per spec decision #18):
  weekly_capacity_hours  = 32h  (for everyone not already set)
  non_scout_weekly_hours = 0h   (for everyone not already set)

Known overrides (spec decision #8, B3):
  will@wearelfb.com      → non_scout_weekly_hours = 4h
  mcconnell@wearelfb.com → non_scout_weekly_hours = 8h

Usage:
    python manage.py seed_user_capacity
    python manage.py seed_user_capacity --force   # overwrite existing values
"""

from __future__ import annotations

from decimal import Decimal

from django.core.management.base import BaseCommand
from django.db import transaction

from user.constants import UserRoleChoices
from user.models import User


# Known non-Scout hours overrides: exact email match (case-insensitive) → hours.
NON_SCOUT_OVERRIDES: dict[str, float] = {
    "will@wearelfb.com": 4.0,
    "mcconnell@wearelfb.com": 8.0,
}

CLIENT_ROLES = {
    UserRoleChoices.CLIENT,
    UserRoleChoices.COMPANY_ADMIN,
    UserRoleChoices.COMPANY_MANAGER,
}

DEFAULT_CAPACITY = Decimal("32.0")
DEFAULT_NON_SCOUT = Decimal("0.0")


def _resolve_non_scout(user: User) -> Decimal:
    """Return the non-Scout hours for a user based on known email overrides."""
    email = (user.email or "").strip().lower()
    if email in NON_SCOUT_OVERRIDES:
        return Decimal(str(NON_SCOUT_OVERRIDES[email]))
    return DEFAULT_NON_SCOUT


def _as_decimal(value) -> Decimal | None:
    if value is None:
        return None
    return Decimal(str(value))


class Command(BaseCommand):
    help = (
        "Seed weekly_capacity_hours and non_scout_weekly_hours on all team users. "
        "Run once after the Throttle Iteration-1 migration. "
        "Use --force to overwrite values that were already set."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--force",
            action="store_true",
            default=False,
            help="Overwrite existing non-null values (default: skip already-set rows).",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            default=False,
            help="Print what would be changed without writing to the database.",
        )

    def handle(self, *args, **options):
        force: bool = options["force"]
        dry_run: bool = options["dry_run"]

        if dry_run:
            self.stdout.write(self.style.WARNING("DRY RUN — no changes will be saved.\n"))

        team_users = User.objects.exclude(role__in=list(CLIENT_ROLES)).order_by("name")

        updated_capacity: list[str] = []
        updated_non_scout: list[str] = []
        skipped: list[str] = []
        to_update: list[User] = []

        for user in team_users:
            changed = False
            current_cap = _as_decimal(user.weekly_capacity_hours)
            current_non_scout = _as_decimal(user.non_scout_weekly_hours)
            desired_non_scout = _resolve_non_scout(user)
            is_override_target = desired_non_scout != DEFAULT_NON_SCOUT

            # Capacity: set when null, or when --force
            if force or current_cap is None:
                if current_cap != DEFAULT_CAPACITY:
                    user.weekly_capacity_hours = DEFAULT_CAPACITY
                    updated_capacity.append(
                        f"  {user.name} ({user.email}) → {DEFAULT_CAPACITY}h"
                    )
                    changed = True

            # Non-scout: set when null; always apply known overrides while still
            # at the migration default (0); overwrite everything with --force.
            should_set_non_scout = (
                force
                or current_non_scout is None
                or (is_override_target and current_non_scout == DEFAULT_NON_SCOUT)
            )
            if should_set_non_scout and current_non_scout != desired_non_scout:
                user.non_scout_weekly_hours = desired_non_scout
                updated_non_scout.append(
                    f"  {user.name} ({user.email}) → {desired_non_scout}h"
                )
                changed = True

            if changed:
                to_update.append(user)
            else:
                skipped.append(f"  {user.name} ({user.email}) — already set, skipped")

        if updated_capacity:
            self.stdout.write(self.style.SUCCESS(
                f"\nSetting weekly_capacity_hours = {DEFAULT_CAPACITY}h:"
            ))
            for line in updated_capacity:
                self.stdout.write(line)

        if updated_non_scout:
            self.stdout.write(self.style.SUCCESS("\nSetting non_scout_weekly_hours:"))
            for line in updated_non_scout:
                self.stdout.write(line)

        if skipped:
            self.stdout.write(self.style.NOTICE(
                f"\nSkipped {len(skipped)} user(s) "
                "(already have values — use --force to overwrite):"
            ))
            for line in skipped:
                self.stdout.write(line)

        if not to_update:
            self.stdout.write(self.style.WARNING("\nNo users needed updating."))
            return

        if dry_run:
            self.stdout.write(self.style.WARNING(
                f"\n[DRY RUN] Would update {len(to_update)} user(s). No changes saved."
            ))
            return

        with transaction.atomic():
            User.objects.bulk_update(
                to_update,
                ["weekly_capacity_hours", "non_scout_weekly_hours"],
            )

        self.stdout.write(self.style.SUCCESS(
            f"\nUpdated {len(to_update)} user(s) successfully."
        ))
