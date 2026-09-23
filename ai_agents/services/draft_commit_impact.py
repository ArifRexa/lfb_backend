"""
Throttle A15 — simulate swimlane utilization impact if a PM-approved draft were committed.
"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from django.utils import timezone

from ai_agents.models import WorkflowDraft
from ai_agents.tools.task_tools import map_role_to_user
from project.services.task_routing import infer_task_type, route_task
from project.services.workload import build_team_swimlane
from project.services.workload_sensitivity import _pct_from_hours
from user.constants import UserRoleChoices
from user.models import User

CLIENT_ROLES = [
    UserRoleChoices.CLIENT,
    UserRoleChoices.COMPANY_ADMIN,
    UserRoleChoices.COMPANY_MANAGER,
]

OVERLOAD_PCT = Decimal("100")


def _current_iso_week() -> tuple[date, date]:
    today = timezone.localdate()
    start = today - timedelta(days=today.weekday())
    return start, start + timedelta(days=6)


def _resolve_task_assignee_id(task: dict[str, Any]) -> int | None:
    role_val = task.get("role")
    if role_val:
        user = map_role_to_user(role_val)
        return user.pk if user else None
    inferred = infer_task_type(task.get("name") or "", task.get("description") or "")
    if inferred:
        user = route_task(inferred)
        return user.pk if user else None
    return None


def _draft_hours_by_user(draft: WorkflowDraft) -> dict[int, Decimal]:
    payload = draft.draft_payload or {}
    tasks = payload.get("tasks") or []
    hours_by_user: dict[int, Decimal] = {}
    for task in tasks:
        if task.get("status") == "skipped":
            continue
        hours = task.get("estimated_hours")
        if hours is None:
            continue
        try:
            h = Decimal(str(hours))
        except Exception:
            continue
        if h <= 0:
            continue
        uid = _resolve_task_assignee_id(task)
        if not uid:
            continue
        hours_by_user[uid] = hours_by_user.get(uid, Decimal("0")) + h
    return hours_by_user


def compute_commit_impact(draft: WorkflowDraft) -> dict[str, Any]:
    """
    Compare team utilization before vs after adding draft task hours (same period).
    """
    payload = draft.draft_payload or {}
    project = payload.get("project") or {}
    period_start, period_end = _current_iso_week()
    extra = _draft_hours_by_user(draft)

    users = list(
        User.objects.exclude(role__in=CLIENT_ROLES).filter(is_active=True).order_by("name")
    )
    swimlane = build_team_swimlane(
        users=users,
        period_start=period_start,
        period_end=period_end,
        sort_by="utilization",
        group_by="person",
        include_pipeline=False,
    )

    member_by_id = {m["user"]["id"]: m for m in swimlane["members"]}
    deltas: list[dict[str, Any]] = []
    for uid, add_hours in extra.items():
        member = member_by_id.get(uid)
        if not member:
            continue
        period_hours = Decimal(str(member["capacity"]["period_hours"]))
        before_assigned = Decimal(str(member["capacity"]["estimated_assigned_hours"]))
        before_pct = Decimal(str(member["capacity"]["utilization_pct"]))
        after_assigned = before_assigned + add_hours
        after_pct = _pct_from_hours(
            after_assigned,
            period_hours,
            Decimal("0"),
            include_pipeline=False,
        )
        deltas.append(
            {
                "user_id": uid,
                "name": member["user"]["name"],
                "before_pct": float(before_pct),
                "after_pct": float(after_pct),
                "added_hours": float(add_hours),
            }
        )

    total_hours = sum(float(v) for v in extra.values())
    any_breaks = any(d["after_pct"] > float(OVERLOAD_PCT) for d in deltas)
    return {
        "project_name": project.get("name") or "Plan",
        "task_count": len([t for t in (payload.get("tasks") or []) if t.get("status") != "skipped"]),
        "total_estimated_hours": round(total_hours, 2),
        "member_deltas": sorted(deltas, key=lambda d: d["after_pct"], reverse=True),
        "any_over_100_after": any_breaks,
        "period": swimlane["period"],
    }


def build_owner_impact_summary(draft: WorkflowDraft) -> str:
    """One-line badge description for Michael (A15)."""
    if draft.status != WorkflowDraft.Status.PM_APPROVED:
        return "Pending owner review of a PM-approved task plan."

    impact = compute_commit_impact(draft)
    name = impact["project_name"]
    count = impact["task_count"]
    total = impact["total_estimated_hours"]
    parts = []
    for d in impact["member_deltas"][:4]:
        parts.append(f"{d['name']} {d['before_pct']:.0f}%→{d['after_pct']:.0f}%")
    delta_text = ", ".join(parts) if parts else "no assignee impact computed"
    breaker = "Someone may exceed 100%." if impact["any_over_100_after"] else "No one breaks 100%."
    pm_name = ""
    if draft.pm_approved_by_id and draft.pm_approved_by:
        pm_name = draft.pm_approved_by.name or "PM"
    lead = f"{pm_name} approved" if pm_name else "PM approved"
    return (
        f"{lead} a {count}-task plan for {name} (est. {total}h total). "
        f"If committed: {delta_text}. {breaker}"
    )
