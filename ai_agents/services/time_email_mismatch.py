"""Badge-1: Time / Email Mismatch — weekly scan (Friday 3 PM CT).

Cross-references TimeTracker hours per (team member, client) against linked
Gmail, Slack, and Fireflies communications for the same calendar week.

Uses existing integration data only — no email parsing or ingestion changes.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.contenttypes.models import ContentType
from django.db.models import Q, Sum
from django.utils import timezone

from ai_agents.models import Badge, BadgeType
from ai_agents.services.badge_rules import OWNER_ROLE_MAP
from project.models.project import Project
from user.constants import UserRoleChoices

RULE_KEY = "time_email_mismatch"

CREATIVE_ROLES = frozenset(
    {
        UserRoleChoices.JR_DESIGNER,
        UserRoleChoices.DESIGN_LEAD,
        UserRoleChoices.JR_PHOTOGRAPHER,
        UserRoleChoices.PHOTOGRAPHER_LEAD,
    }
)
PRODUCTION_ROLES = frozenset(
    {
        UserRoleChoices.JR_PRODUCTION,
        UserRoleChoices.PRODUCTION_LEAD,
        UserRoleChoices.WAREHOUSE,
    }
)

MISMATCH_DESCRIPTION = (
    "{user_name} logged {hours:.1f}h on {client_name} this week with no "
    "recorded client communications."
)


def threshold_hours() -> float:
    return float(getattr(settings, "TIME_EMAIL_MISMATCH_THRESHOLD_HOURS", 4))


def new_hire_exclusion_days() -> int:
    return int(getattr(settings, "TIME_EMAIL_MISMATCH_NEW_HIRE_DAYS", 14))


def current_week_bounds(reference: date | None = None) -> tuple[date, date]:
    today = reference or timezone.localdate()
    monday = today - timedelta(days=today.weekday())
    sunday = monday + timedelta(days=6)
    return monday, sunday


def supervisor_role_key_for_user(user) -> str:
    role = getattr(user, "role", None)
    if role in PRODUCTION_ROLES:
        return "production_manager"
    if role in CREATIVE_ROLES:
        return "design_lead"
    return "owner"


def _resolve_user_by_role(role_key: str):
    User = get_user_model()
    target_role = OWNER_ROLE_MAP.get(role_key)
    if target_role is None:
        return None
    return User.objects.filter(role=target_role, is_active=True).first()


def _active_team_users():
    User = get_user_model()
    return User.objects.filter(is_active=True).exclude(role=UserRoleChoices.CLIENT).filter(
        Q(access_halt_reason="") | Q(access_halt_reason__isnull=True),
    )


def _is_new_hire(user, *, reference: date | None = None) -> bool:
    created = getattr(user, "created_at", None)
    if created is None:
        return False
    today = reference or timezone.localdate()
    if today < created.date():
        return True
    days = (today - created.date()).days
    return days < new_hire_exclusion_days()


def _hours_by_client(user, week_start: date, week_end: date) -> dict[int, Decimal]:
    from project.models.task import TimeTracker

    rows = (
        TimeTracker.objects.filter(
            user=user,
            date__gte=week_start,
            date__lte=week_end,
            task__project__client_id__isnull=False,
        )
        .values("task__project__client_id")
        .annotate(total=Sum("total_duration"))
    )
    result: dict[int, Decimal] = {}
    for row in rows:
        client_id = row["task__project__client_id"]
        total = row["total"] or timedelta(0)
        hours = Decimal(str(total.total_seconds())) / Decimal("3600")
        if hours > 0:
            result[client_id] = result.get(client_id, Decimal("0")) + hours
    return result


def _primary_project_for_hours(user, client_id: int, week_start: date, week_end: date):
    from project.models.task import TimeTracker

    row = (
        TimeTracker.objects.filter(
            user=user,
            date__gte=week_start,
            date__lte=week_end,
            task__project__client_id=client_id,
        )
        .values("task__project_id")
        .annotate(total=Sum("total_duration"))
        .order_by("-total")
        .first()
    )
    if not row:
        return None
    return Project.objects.filter(pk=row["task__project_id"]).first()


def _slack_message_date(message_ts: str) -> date | None:
    if not message_ts:
        return None
    try:
        seconds = float(str(message_ts).split(".")[0])
        return datetime.fromtimestamp(seconds, tz=timezone.get_current_timezone()).date()
    except (TypeError, ValueError, OSError):
        return None


def _slack_user_matches(user, slack_user_id: str | None, slack_user_name: str | None) -> bool:
    if not slack_user_id and not slack_user_name:
        return False
    email_local = (user.email or "").split("@")[0].lower()
    name_parts = (user.name or "").lower().split()
    candidates = {email_local, *(name_parts)}
    haystack = f"{slack_user_id or ''} {slack_user_name or ''}".lower()
    return any(part and part in haystack for part in candidates)


def user_has_client_comms(user, client_id: int, week_start: date, week_end: date) -> bool:
    """Return True when the team member has linked comms for this client in the week."""
    project_ids = list(
        Project.objects.filter(client_id=client_id).values_list("id", flat=True)
    )
    if not project_ids:
        return False

    from integration.models.fireflies import FirefliesMeeting
    from integration.models.gmail import GmailEmail
    from integration.models.slack import ProjectSlackChannel, SlackMessage

    if GmailEmail.objects.filter(
        project_id__in=project_ids,
        received_at__date__gte=week_start,
        received_at__date__lte=week_end,
    ).filter(
        Q(gmail_account__user=user) | Q(sender_email__iexact=user.email)
    ).exists():
        return True

    meetings = FirefliesMeeting.objects.filter(
        project_id__in=project_ids,
        meeting_date__date__gte=week_start,
        meeting_date__date__lte=week_end,
    )
    for meeting in meetings.iterator():
        if meeting.recorded_by_id == user.pk:
            return True
        for participant in meeting.participants or []:
            if isinstance(participant, dict):
                email = (participant.get("email") or "").lower()
                if email and email == user.email.lower():
                    return True
            elif isinstance(participant, str) and user.email.lower() in participant.lower():
                return True
        organizer = (meeting.organizer_email or "").lower()
        if organizer and organizer == user.email.lower():
            return True

    channel_ids = list(
        ProjectSlackChannel.objects.filter(project_id__in=project_ids).values_list(
            "slack_channel_id", flat=True
        )
    )
    if channel_ids:
        for msg in SlackMessage.objects.filter(channel_id__in=channel_ids).only(
            "message_ts", "slack_user_id", "slack_user_name"
        ).iterator():
            msg_date = _slack_message_date(msg.message_ts)
            if msg_date is None or not (week_start <= msg_date <= week_end):
                continue
            if _slack_user_matches(user, msg.slack_user_id, msg.slack_user_name):
                return True

    return False


def mismatch_still_applies(
    user,
    client_id: int,
    week_start: date,
    week_end: date,
    *,
    threshold: float | None = None,
) -> bool:
    threshold = threshold if threshold is not None else threshold_hours()
    hours = _hours_by_client(user, week_start, week_end).get(client_id, Decimal("0"))
    if float(hours) < threshold:
        return False
    return not user_has_client_comms(user, client_id, week_start, week_end)


def _open_mismatch_badge(project, team_member_id: int, week_monday: str):
    project_ct = ContentType.objects.get_for_model(Project)
    return Badge.objects.filter(
        rule_key=RULE_KEY,
        content_type=project_ct,
        object_id=project.pk,
        resolved_at__isnull=True,
        resolution_data__team_member_id=team_member_id,
        resolution_data__week_monday=week_monday,
    ).first()


def _create_mismatch_badge(user, client, project, hours: Decimal, week_start: date):
    supervisor_key = supervisor_role_key_for_user(user)
    supervisor = _resolve_user_by_role(supervisor_key)
    if supervisor is None:
        supervisor = user

    week_monday = str(week_start)
    existing = _open_mismatch_badge(project, user.pk, week_monday)
    if existing:
        return None

    client_name = getattr(client, "name", None) or client.email
    badge = Badge.objects.create(
        badge_type=BadgeType.WARNING,
        content_type=ContentType.objects.get_for_model(Project),
        object_id=project.pk,
        description=MISMATCH_DESCRIPTION.format(
            user_name=user.name,
            hours=float(hours),
            client_name=client_name,
        ),
        rule_key=RULE_KEY,
        owner=supervisor,
        resolution_data={
            "team_member_id": user.pk,
            "team_member_name": user.name,
            "client_id": client.pk,
            "client_name": client_name,
            "week_monday": week_monday,
            "hours_logged": float(hours),
            "supervisor_role_key": supervisor_key,
        },
    )
    badge.routed_to.set([supervisor])
    return badge


def refresh_open_mismatch_badges(week_start: date | None = None) -> dict:
    """Auto-resolve open badges whose mismatch condition cleared."""
    week_start, week_end = current_week_bounds(week_start)
    week_monday = str(week_start)
    project_ct = ContentType.objects.get_for_model(Project)
    resolved = 0

    badges = Badge.objects.filter(
        rule_key=RULE_KEY,
        content_type=project_ct,
        resolved_at__isnull=True,
        resolution_data__week_monday=week_monday,
    )
    User = get_user_model()
    for badge in badges.iterator():
        data = badge.resolution_data or {}
        user_id = data.get("team_member_id")
        client_id = data.get("client_id")
        if not user_id or not client_id:
            continue
        user = User.objects.filter(pk=user_id).first()
        if user is None:
            continue
        if not mismatch_still_applies(user, client_id, week_start, week_end):
            badge.resolve(method="auto", note="mismatch condition cleared on re-scan")
            resolved += 1
    return {"resolved": resolved}


def run_weekly_time_email_mismatch_scan(reference: date | None = None) -> dict:
    """Friday scan — detect mismatches and create supervisor badges."""
    week_start, week_end = current_week_bounds(reference)
    refresh = refresh_open_mismatch_badges(week_start)
    created = 0
    skipped = 0
    threshold = threshold_hours()

    User = get_user_model()
    for user in _active_team_users().iterator():
        if _is_new_hire(user):
            skipped += 1
            continue

        hours_map = _hours_by_client(user, week_start, week_end)
        for client_id, hours in hours_map.items():
            if float(hours) < threshold:
                continue
            if user_has_client_comms(user, client_id, week_start, week_end):
                continue

            client = User.objects.filter(pk=client_id, role=UserRoleChoices.CLIENT).first()
            if client is None:
                skipped += 1
                continue

            project = _primary_project_for_hours(user, client_id, week_start, week_end)
            if project is None:
                skipped += 1
                continue

            badge = _create_mismatch_badge(user, client, project, hours, week_start)
            if badge:
                created += 1
            else:
                skipped += 1

    return {
        "created": created,
        "skipped": skipped,
        "resolved": refresh["resolved"],
        "week_monday": str(week_start),
        "threshold_hours": threshold,
    }
