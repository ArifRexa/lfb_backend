"""Badge B11 — team utilization threshold alerts (85% heavy, 100% overloaded)."""

from __future__ import annotations

import logging
from datetime import date, timedelta
from decimal import Decimal

from django.contrib.contenttypes.models import ContentType
from django.utils import timezone

from ai_agents.models import Badge, BadgeType
from project.constants import TaskStatusChoices
from project.services.workload import _member_dict, fetch_tasks_for_users
from user.constants import UserRoleChoices
from user.models import User

logger = logging.getLogger(__name__)

RULE_KEY_HEAVY = "team_utilization_heavy"
RULE_KEY_OVERLOADED = "team_utilization_overloaded"

THRESHOLD_HEAVY = Decimal("85")
THRESHOLD_OVERLOADED = Decimal("100")

CLIENT_ROLES = [
    UserRoleChoices.CLIENT,
    UserRoleChoices.COMPANY_ADMIN,
    UserRoleChoices.COMPANY_MANAGER,
]


def _swimlane_user_queryset():
    return (
        User.objects.exclude(role__in=CLIENT_ROLES)
        .filter(is_active=True)
        .order_by("name")
    )


def _current_week_period(today: date | None = None) -> tuple[date, date]:
    """Monday–Sunday week containing ``today`` (local date)."""
    today = today or timezone.localdate()
    start = today - timedelta(days=today.weekday())
    end = start + timedelta(days=6)
    return start, end


def _resolve_owner_user():
    return User.objects.filter(role=UserRoleChoices.OWNER, is_active=True).first()


def _open_badge_for_subject(rule_key: str, subject_user: User):
    user_ct = ContentType.objects.get_for_model(subject_user)
    return Badge.objects.filter(
        rule_key=rule_key,
        content_type=user_ct,
        object_id=subject_user.pk,
        resolved_at__isnull=True,
    ).first()


def _get_or_create_state(subject_user: User, threshold_key: str):
    from ai_agents.models import UtilizationAlertState

    state, _ = UtilizationAlertState.objects.get_or_create(
        user=subject_user,
        threshold_key=threshold_key,
        defaults={"is_above": False},
    )
    return state


def _create_utilization_badge(
    *,
    subject_user: User,
    rule_key: str,
    utilization_pct: Decimal,
    threshold_label: str,
):
    owner = _resolve_owner_user()
    if owner is None:
        logger.warning("No owner user for utilization badge; skipping")
        return None

    if _open_badge_for_subject(rule_key, subject_user):
        return None

    user_ct = ContentType.objects.get_for_model(subject_user)
    description = (
        f"{subject_user.name} crossed {threshold_label} utilization "
        f"({utilization_pct}% assigned vs period capacity)."
    )
    badge = Badge.objects.create(
        badge_type=BadgeType.WARNING,
        content_type=user_ct,
        object_id=subject_user.pk,
        description=description,
        rule_key=rule_key,
        owner=owner,
        resolution_data={
            "subject_user_id": subject_user.pk,
            "utilization_pct": float(utilization_pct),
            "threshold": threshold_label,
            "evaluated_on": str(timezone.localdate()),
        },
    )
    badge.routed_to.set([owner])
    return badge


def _evaluate_threshold(
    *,
    subject_user: User,
    utilization_pct: Decimal,
    threshold: Decimal,
    threshold_key: str,
    rule_key: str,
    threshold_label: str,
) -> bool:
    state = _get_or_create_state(subject_user, threshold_key)
    above = utilization_pct >= threshold

    created = False
    if above and not state.is_above:
        if _create_utilization_badge(
            subject_user=subject_user,
            rule_key=rule_key,
            utilization_pct=utilization_pct,
            threshold_label=threshold_label,
        ):
            created = True
        state.is_above = True
        state.save(update_fields=["is_above", "updated_at"])
    elif not above and state.is_above:
        state.is_above = False
        state.save(update_fields=["is_above", "updated_at"])
        _resolve_open_utilization_badges(subject_user, rule_key)

    return created


def _resolve_open_utilization_badges(subject_user: User, rule_key: str) -> None:
    user_ct = ContentType.objects.get_for_model(subject_user)
    badges = Badge.objects.filter(
        rule_key=rule_key,
        content_type=user_ct,
        object_id=subject_user.pk,
        resolved_at__isnull=True,
    )
    for badge in badges:
        badge.resolve(method="auto", note="Utilization dropped below threshold")


def run_utilization_overload_scan(
    *,
    period_start: date | None = None,
    period_end: date | None = None,
) -> dict:
    """
    Scan team members for utilization threshold crossings (fire-once until drop below).
    """
    if period_start is None or period_end is None:
        period_start, period_end = _current_week_period()

    users = list(_swimlane_user_queryset())
    user_ids = {u.pk for u in users}
    tasks_by_user = fetch_tasks_for_users(user_ids, period_start, period_end)

    heavy_created = 0
    overloaded_created = 0

    for user in users:
        member = _member_dict(user, tasks_by_user.get(user.pk, []), period_start, period_end)
        pct = Decimal(str(member["capacity"]["utilization_pct"]))

        if _evaluate_threshold(
            subject_user=user,
            utilization_pct=pct,
            threshold=THRESHOLD_HEAVY,
            threshold_key="85",
            rule_key=RULE_KEY_HEAVY,
            threshold_label="85%",
        ):
            heavy_created += 1

        if _evaluate_threshold(
            subject_user=user,
            utilization_pct=pct,
            threshold=THRESHOLD_OVERLOADED,
            threshold_key="100",
            rule_key=RULE_KEY_OVERLOADED,
            threshold_label="100%",
        ):
            overloaded_created += 1

    return {
        "heavy_created": heavy_created,
        "overloaded_created": overloaded_created,
        "period_start": str(period_start),
        "period_end": str(period_end),
        "users_scanned": len(users),
    }
