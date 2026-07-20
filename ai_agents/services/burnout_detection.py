"""Badge-3: Warehouse burnout + inactivity detection (daily 6 PM CT)."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.contenttypes.models import ContentType
from django.db.models import Q
from django.utils import timezone

from ai_agents.models import Badge, BadgeType
from ai_agents.services.badge_rules import OWNER_ROLE_MAP
from project.constants import TaskStatusChoices
from user.constants import UserRoleChoices

RULE_KEY_BURNOUT = "warehouse_burnout"
RULE_KEY_NO_ACTIVITY = "warehouse_no_activity"

BURNOUT_DESCRIPTION = (
    "{user_name} completed {today_count} warehouse tasks today — "
    "{pct:.0f}% above their 30-day average ({avg:.1f}/day) for "
    "{streak_days} consecutive working days."
)
NO_ACTIVITY_DESCRIPTION = (
    "{user_name} has had zero warehouse task completions for "
    "{streak_days} consecutive working days."
)


def burnout_threshold_pct() -> float:
    return float(getattr(settings, "BURNOUT_THRESHOLD_PCT", 35))


def burnout_streak_days() -> int:
    return int(getattr(settings, "BURNOUT_STREAK_DAYS", 3))


def inactivity_streak_days() -> int:
    return int(getattr(settings, "WAREHOUSE_INACTIVITY_STREAK_DAYS", 3))


def auto_resolve_below_avg_days() -> int:
    return int(getattr(settings, "BURNOUT_AUTO_RESOLVE_BELOW_AVG_DAYS", 2))


def is_working_day(day: date) -> bool:
    return day.weekday() < 5


def previous_working_days(end: date, count: int) -> list[date]:
    days: list[date] = []
    cursor = end
    while len(days) < count:
        if is_working_day(cursor):
            days.append(cursor)
        cursor -= timedelta(days=1)
        if (end - cursor).days > 90:
            break
    return list(reversed(days))


def warehouse_workers():
    User = get_user_model()
    return User.objects.filter(
        is_active=True,
        role=UserRoleChoices.WAREHOUSE,
    ).filter(Q(access_halt_reason="") | Q(access_halt_reason__isnull=True))


def completed_warehouse_count(user, day: date) -> int:
    from project.models.task import Task

    return Task.objects.filter(
        assignee=user,
        status=TaskStatusChoices.COMPLETED,
        completed_at__date=day,
    ).count()


def rolling_average_daily_completions(user, *, through: date, window_days: int = 30) -> float:
    """Average completed warehouse tasks per working day in the lookback window."""
    start = through - timedelta(days=window_days)
    total = 0
    working = 0
    cursor = start
    while cursor <= through:
        if is_working_day(cursor):
            total += completed_warehouse_count(user, cursor)
            working += 1
        cursor += timedelta(days=1)
    if working == 0:
        return 0.0
    return total / working


def _is_above_burnout_threshold(count: int, average: float) -> bool:
    if average <= 0:
        return count > 0
    threshold = average * (1 + burnout_threshold_pct() / 100)
    return count >= threshold


def burnout_streak_length(user, *, through: date) -> int:
    streak = 0
    cursor = through
    while is_working_day(cursor) or streak == 0:
        if not is_working_day(cursor):
            cursor -= timedelta(days=1)
            continue
        avg = rolling_average_daily_completions(user, through=cursor)
        count = completed_warehouse_count(user, cursor)
        if _is_above_burnout_threshold(count, avg):
            streak += 1
            cursor -= timedelta(days=1)
        else:
            break
        if (through - cursor).days > 60:
            break
    return streak


def inactivity_streak_length(user, *, through: date) -> int:
    streak = 0
    cursor = through
    while True:
        if not is_working_day(cursor):
            cursor -= timedelta(days=1)
            if (through - cursor).days > 60:
                break
            continue
        if completed_warehouse_count(user, cursor) == 0:
            streak += 1
            cursor -= timedelta(days=1)
        else:
            break
        if streak > 30:
            break
    return streak


def below_average_streak_length(user, *, through: date) -> int:
    streak = 0
    cursor = through
    while True:
        if not is_working_day(cursor):
            cursor -= timedelta(days=1)
            if (through - cursor).days > 30:
                break
            continue
        avg = rolling_average_daily_completions(user, through=cursor)
        count = completed_warehouse_count(user, cursor)
        if count < avg:
            streak += 1
            cursor -= timedelta(days=1)
        else:
            break
        if streak > 10:
            break
    return streak


def is_burnout_suppressed(user, rule_key: str, *, today: date | None = None) -> bool:
    today = today or timezone.localdate()
    user_ct = ContentType.objects.get_for_model(user)
    badge = (
        Badge.objects.filter(
            rule_key=rule_key,
            content_type=user_ct,
            object_id=user.pk,
            resolved_at__isnull=False,
        )
        .order_by("-resolved_at")
        .first()
    )
    if badge is None:
        return False
    data = badge.resolution_data or {}
    if data.get("action") != "burnout_suppress_until":
        return False
    until_raw = data.get("suppress_until")
    if not until_raw:
        return False
    try:
        until = date.fromisoformat(str(until_raw))
    except ValueError:
        return False
    return today <= until


def _resolve_user_by_role(role_key: str):
    User = get_user_model()
    target_role = OWNER_ROLE_MAP.get(role_key)
    if target_role is None:
        return None
    return User.objects.filter(role=target_role, is_active=True).first()


def _open_badge(user, rule_key: str):
    user_ct = ContentType.objects.get_for_model(user)
    return Badge.objects.filter(
        rule_key=rule_key,
        content_type=user_ct,
        object_id=user.pk,
        resolved_at__isnull=True,
    ).first()


def _route_burnout_badge(badge):
    andy = _resolve_user_by_role("owner")
    jana = _resolve_user_by_role("production_manager")
    routed = [u for u in (andy, jana) if u is not None]
    if routed:
        badge.routed_to.set(routed)
        badge.owner = routed[0]
        badge.save(update_fields=["owner", "updated_at"])


def _route_inactivity_badge(badge):
    jana = _resolve_user_by_role("production_manager")
    if jana:
        badge.owner = jana
        badge.save(update_fields=["owner", "updated_at"])
        badge.routed_to.set([jana])


def create_burnout_badge(user, *, through: date, streak_days: int):
    if is_burnout_suppressed(user, RULE_KEY_BURNOUT, today=through):
        return None
    if _open_badge(user, RULE_KEY_BURNOUT):
        return None

    today_count = completed_warehouse_count(user, through)
    avg = rolling_average_daily_completions(user, through=through)
    pct = ((today_count - avg) / avg * 100) if avg > 0 else 100.0

    user_ct = ContentType.objects.get_for_model(user)
    badge = Badge.objects.create(
        badge_type=BadgeType.WARNING,
        content_type=user_ct,
        object_id=user.pk,
        description=BURNOUT_DESCRIPTION.format(
            user_name=user.name,
            today_count=today_count,
            pct=pct,
            avg=avg,
            streak_days=streak_days,
        ),
        rule_key=RULE_KEY_BURNOUT,
        owner=user,
        resolution_data={
            "streak_days": streak_days,
            "rolling_average": round(avg, 2),
            "today_count": today_count,
            "evaluated_on": str(through),
        },
    )
    _route_burnout_badge(badge)
    return badge


def create_inactivity_badge(user, *, through: date, streak_days: int):
    if is_burnout_suppressed(user, RULE_KEY_NO_ACTIVITY, today=through):
        return None
    if _open_badge(user, RULE_KEY_NO_ACTIVITY):
        return None

    user_ct = ContentType.objects.get_for_model(user)
    badge = Badge.objects.create(
        badge_type=BadgeType.WARNING,
        content_type=user_ct,
        object_id=user.pk,
        description=NO_ACTIVITY_DESCRIPTION.format(
            user_name=user.name,
            streak_days=streak_days,
        ),
        rule_key=RULE_KEY_NO_ACTIVITY,
        owner=user,
        resolution_data={
            "streak_days": streak_days,
            "evaluated_on": str(through),
        },
    )
    _route_inactivity_badge(badge)
    return badge


def auto_resolve_recovered_burnout_badges(*, through: date | None = None) -> dict:
    """Auto-resolve burnout badges after workload drops below average."""
    through = through or timezone.localdate()
    user_ct = ContentType.objects.get_for_model(get_user_model())
    resolved = 0
    badges = Badge.objects.filter(
        rule_key=RULE_KEY_BURNOUT,
        content_type=user_ct,
        resolved_at__isnull=True,
    )
    User = get_user_model()
    for badge in badges.iterator():
        user = User.objects.filter(pk=badge.object_id).first()
        if user is None:
            continue
        below = below_average_streak_length(user, through=through)
        if below >= auto_resolve_below_avg_days():
            badge.resolve(
                method="auto",
                note=f"workload below average for {below} consecutive working days",
            )
            resolved += 1
    return {"resolved": resolved}


def run_daily_warehouse_burnout_scan(*, through: date | None = None) -> dict:
    """Daily scan for burnout and inactivity badges."""
    through = through or timezone.localdate()
    auto = auto_resolve_recovered_burnout_badges(through=through)

    burnout_created = 0
    inactivity_created = 0
    skipped = 0

    for user in warehouse_workers().iterator():
        b_streak = burnout_streak_length(user, through=through)
        if b_streak >= burnout_streak_days():
            if create_burnout_badge(user, through=through, streak_days=b_streak):
                burnout_created += 1
            else:
                skipped += 1
        else:
            i_streak = inactivity_streak_length(user, through=through)
            if i_streak >= inactivity_streak_days():
                if create_inactivity_badge(user, through=through, streak_days=i_streak):
                    inactivity_created += 1
                else:
                    skipped += 1
            else:
                skipped += 1

    return {
        "burnout_created": burnout_created,
        "inactivity_created": inactivity_created,
        "skipped": skipped,
        "auto_resolved": auto["resolved"],
        "evaluated_on": str(through),
    }
