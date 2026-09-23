"""
Throttle A14 — shared entry for AnalyzeWorkloadSensitivityTool (wraps B20 only).
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from django.utils import timezone

from project.services.workload_sensitivity import analyze_workload_sensitivity
from user.constants import UserRoleChoices
from user.models import User

CLIENT_ROLES = [
    UserRoleChoices.CLIENT,
    UserRoleChoices.COMPANY_ADMIN,
    UserRoleChoices.COMPANY_MANAGER,
]


def _current_iso_week() -> tuple[date, date]:
    today = timezone.localdate()
    start = today - timedelta(days=today.weekday())
    end = start + timedelta(days=6)
    return start, end


def get_swimlane_staff_users(
    *,
    role: str | None = None,
    user_ids: list[int] | None = None,
) -> list[User]:
    qs = (
        User.objects.exclude(role__in=CLIENT_ROLES)
        .filter(is_active=True)
        .order_by("name")
    )
    if role:
        qs = qs.filter(role=role)
    if user_ids:
        qs = qs.filter(pk__in=user_ids)
    return list(qs)


def run_workload_sensitivity_analysis(
    *,
    target_utilization_pct: float,
    include_pipeline: bool = False,
    start_date: date | None = None,
    end_date: date | None = None,
    role: str | None = None,
    user_ids: list[int] | None = None,
    include_tentative: bool = True,
) -> dict[str, Any]:
    """
    Call B20 analyze_workload_sensitivity with swimlane staff selection.
    Does not duplicate ranking or move simulation.
    """
    if start_date is None and end_date is None:
        start_date, end_date = _current_iso_week()
    elif start_date is None or end_date is None:
        return {
            "error": "Provide both start_date and end_date, or omit both for current ISO week."
        }
    if end_date < start_date:
        return {"error": "end_date must be on or after start_date."}

    users = get_swimlane_staff_users(role=role, user_ids=user_ids)
    if not users:
        return {"error": "No team members matched the requested filters."}

    return analyze_workload_sensitivity(
        users=users,
        period_start=start_date,
        period_end=end_date,
        target_utilization_pct=target_utilization_pct,
        include_pipeline=include_pipeline,
        include_tentative=include_tentative,
    )
