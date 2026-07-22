"""Badge-2 Thursday Time Review helpers."""

from __future__ import annotations

from datetime import timedelta

from django.contrib.auth import get_user_model
from django.contrib.contenttypes.models import ContentType
from django.db.models import Q, Sum
from django.utils import timezone

from ai_agents.models import Badge, BadgeType

RULE_KEY = "weekly_time_review"
TIME_REVIEW_DESCRIPTION = (
    "Weekly time review — verify your time entries are accurate before "
    "Friday billing. [Review My Time →]"
)
ZERO_TIME_DESCRIPTION = "No time logged this week."


def current_week_monday():
    today = timezone.localdate()
    return today - timedelta(days=today.weekday())


def user_has_time_this_week(user) -> bool:
    from project.models.task import TimeTracker

    monday = current_week_monday()
    return TimeTracker.objects.filter(user=user, date__gte=monday).exists()


def user_week_minutes(user) -> int:
    from project.models.task import TimeTracker

    monday = current_week_monday()
    total = (
        TimeTracker.objects.filter(user=user, date__gte=monday)
        .aggregate(total=Sum("total_duration"))
        .get("total")
    )
    if not total:
        return 0
    return int(total.total_seconds() // 60)


def _active_team_users():
    User = get_user_model()
    return User.objects.filter(
        is_active=True,
    ).exclude(
        role="client",
    ).filter(
        Q(access_halt_reason="") | Q(access_halt_reason__isnull=True),
    )


def create_thursday_time_review_badges():
    """Create one open weekly time review badge per active team member."""
    User = get_user_model()
    user_ct = ContentType.objects.get_for_model(User)
    created = 0
    skipped = 0

    for user in _active_team_users().iterator():
        if Badge.objects.filter(
            rule_key=RULE_KEY,
            content_type=user_ct,
            object_id=user.pk,
            resolved_at__isnull=True,
        ).exists():
            skipped += 1
            continue

        has_time = user_has_time_this_week(user)
        badge = Badge.objects.create(
            badge_type=BadgeType.INFO,
            content_type=user_ct,
            object_id=user.pk,
            description=TIME_REVIEW_DESCRIPTION if has_time else ZERO_TIME_DESCRIPTION,
            rule_key=RULE_KEY,
            owner=user,
            resolution_data={
                "week_monday": str(current_week_monday()),
                "has_time": has_time,
                "minutes_logged": user_week_minutes(user),
            },
        )
        badge.routed_to.set([user])
        created += 1

    return {"created": created, "skipped": skipped}


def auto_resolve_time_review_for_user(user, *, method: str = "human", note: str = ""):
    """Resolve open weekly time review badges when the user visits time tracking."""
    user_ct = ContentType.objects.get_for_model(user)
    badges = Badge.objects.filter(
        rule_key=RULE_KEY,
        content_type=user_ct,
        object_id=user.pk,
        resolved_at__isnull=True,
    )
    resolved = 0
    for badge in badges:
        badge.resolve(
            method=method,
            note=note or "time page visited",
        )
        resolved += 1
    return resolved


def auto_resolve_friday_time_review_badges():
    """Friday 5 PM sweep — auto-resolve all open weekly time review badges."""
    user_ct = ContentType.objects.get_for_model(get_user_model())
    badges = Badge.objects.filter(
        rule_key=RULE_KEY,
        content_type=user_ct,
        resolved_at__isnull=True,
    )
    resolved = 0
    for badge in badges.iterator():
        badge.resolve(method="auto", note="Friday 5 PM auto-resolve")
        resolved += 1
    return {"resolved": resolved}
