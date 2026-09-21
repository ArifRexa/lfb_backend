"""
Workload / swimlane computation service — Throttle.

Public surface:
  build_team_swimlane(..., include_pipeline=False) -> dict
  summarize_user_workload(user, period_start, period_end) -> dict
"""

from __future__ import annotations

import math
from collections import defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal

from django.db.models import Prefetch, Q
from django.utils import timezone

from project.constants import (
    OpportunityStatusChoices,
    TaskStatusChoices,
    TaskTypeChoices,
)
from project.models import Opportunity, Task
from project.task_vertical import vertical_role_map

WORKFLOW_TYPE_TASK_PLANNING = "task_planning"


WORKDAY_HOURS = 6  # productive hours per workday — used for synthetic-start calc

# Utilisation status thresholds
PCT_OPTIMAL = Decimal("60")
PCT_HEAVY = Decimal("85")
PCT_OVERLOADED = Decimal("100")

# Task statuses counted as "active work" for the swimlane
ACTIVE_STATUSES = [
    TaskStatusChoices.PENDING,
    TaskStatusChoices.IN_PROGRESS,
    TaskStatusChoices.BLOCKED,
    TaskStatusChoices.PAUSED,
    TaskStatusChoices.SUBMITTED,
    TaskStatusChoices.AWAITING_APPROVAL,
    TaskStatusChoices.REVIEW,
]

_TASK_TYPE_LABELS = dict(TaskTypeChoices.choices)
_VERTICAL_LABELS = dict(
    (key, label)
    for key, label in (
        ("design", "Design"),
        ("production", "Production"),
        ("social", "Social"),
        ("architecture", "Architecture"),
        ("photography", "Photography"),
        ("warehouse", "Warehouse"),
        ("other", "Other"),
    )
)


def _status_from_pct(pct: Decimal) -> str:
    """Map utilisation % to a named status band."""
    if pct < PCT_OPTIMAL:
        return "under"
    if pct < PCT_HEAVY:
        return "optimal"
    if pct <= PCT_OVERLOADED:  # 85–100% inclusive = heavy; >100 = overloaded
        return "heavy"
    return "overloaded"


def _working_days(start: date, end: date) -> int:
    """Count Mon–Fri days between start and end (inclusive)."""
    if end < start:
        return 0
    days = 0
    current = start
    while current <= end:
        if current.weekday() < 5:  # 0=Mon … 4=Fri
            days += 1
        current += timedelta(days=1)
    return days


def _to_date(value) -> date | None:
    """Normalise a date/datetime field to a plain date."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    return value


def _derived_start(task: Task) -> date | None:
    """
    Unclamped visual/logical start for a task.

    If start_at is set, use it. Otherwise derive from due_at:
        due_at − ceil(estimated_hours / WORKDAY_HOURS) days
    """
    if task.start_at:
        return _to_date(task.start_at)

    due = _to_date(task.due_at)
    if due is None:
        return None

    if task.estimated_hours:
        days_needed = math.ceil(float(task.estimated_hours) / WORKDAY_HOURS)
        return due - timedelta(days=max(days_needed, 1))
    return due - timedelta(days=1)


def _task_end(task: Task) -> date | None:
    """End date used for period-overlap checks."""
    return _to_date(task.due_at) or _to_date(task.start_at)


def _task_overlaps_period(task: Task, period_start: date, period_end: date) -> bool:
    """True when the task's date span overlaps [period_start, period_end]."""
    start = _derived_start(task)
    end = _task_end(task)
    if start is None and end is None:
        return False
    if start is None:
        start = end
    if end is None:
        end = start
    return start <= period_end and end >= period_start


def _is_capacity_free(task: Task) -> bool:
    return task.status == TaskStatusChoices.BLOCKED and task.block_frees_capacity


def _hours_for_utilisation(task: Task) -> Decimal:
    """
    Hours that count toward utilisation for a top-level task.

    Prefer rolled-up subtask estimates when children exist; fall back to the
    parent estimate. Blocked tasks with block_frees_capacity are excluded
    (parent and matching children).
    """
    if _is_capacity_free(task):
        return Decimal("0")

    subtasks: list[Task] = list(getattr(task, "_prefetched_subtasks", []))
    if subtasks:
        total = Decimal("0")
        for st in subtasks:
            if _is_capacity_free(st):
                continue
            if st.estimated_hours:
                total += Decimal(str(st.estimated_hours))
        if total > 0:
            return total
        # Children present but none have estimates — fall back to parent
        if task.estimated_hours:
            return Decimal(str(task.estimated_hours))
        return Decimal("0")

    if task.estimated_hours:
        return Decimal(str(task.estimated_hours))
    return Decimal("0")


def _serialise_task(task: Task, period_start: date) -> dict:
    """
    Serialise a single Task (and its pre-fetched subtasks) into the swimlane
    shape. Children are pre-fetched onto `task._prefetched_subtasks`.
    """
    project = task.project
    client = getattr(project, "client", None) if project else None

    subtasks: list[Task] = list(getattr(task, "_prefetched_subtasks", []))
    subtask_dicts = [_serialise_task(st, period_start) for st in subtasks]

    # Total estimated hours: sum of children, or the task's own estimate
    if subtasks:
        total_estimated = sum(
            float(st.estimated_hours) if st.estimated_hours else 0.0
            for st in subtasks
            if not _is_capacity_free(st)
        )
        if total_estimated == 0 and task.estimated_hours and not _is_capacity_free(task):
            total_estimated = float(task.estimated_hours)
    else:
        total_estimated = (
            float(task.estimated_hours)
            if task.estimated_hours and not _is_capacity_free(task)
            else 0.0
        )

    derived_start = _derived_start(task)
    # Clamp display start into the visible period for bar rendering
    start_date = (
        max(derived_start, period_start) if derived_start else None
    )
    due_date = _to_date(task.due_at)

    return {
        "id": task.pk,
        "name": task.name,
        "task_type": task.task_type,
        "task_type_display": _TASK_TYPE_LABELS.get(task.task_type or "", ""),
        "complexity": task.complexity,
        "estimated_hours": float(task.estimated_hours) if task.estimated_hours else None,
        "start_at": start_date.isoformat() if start_date else None,
        "due_at": due_date.isoformat() if due_date else None,
        "status": task.status,
        "is_blocked": task.status == TaskStatusChoices.BLOCKED,
        "block_frees_capacity": task.block_frees_capacity,
        "project": {"id": project.pk, "name": project.name} if project else None,
        "client": {"id": client.pk, "name": client.name} if client else None,
        "assignee_id": task.assignee_id,
        "parent": (
            {"id": task.parent_id, "name": task.parent.name}
            if task.parent_id and task.parent
            else None
        ),
        "subtasks": subtask_dicts,
        "total_estimated_hours": round(total_estimated, 2),
        "is_projected": False,
        "is_tentative": False,
    }


def _derived_start_from_draft(entry: dict) -> date | None:
    due_raw = entry.get("due_at")
    if due_raw is None:
        return None
    if isinstance(due_raw, datetime):
        due = due_raw.date()
    elif isinstance(due_raw, date):
        due = due_raw
    else:
        try:
            due = datetime.fromisoformat(str(due_raw).replace("Z", "+00:00")).date()
        except ValueError:
            return None

    eh = entry.get("estimated_hours")
    if eh:
        days_needed = math.ceil(float(eh) / WORKDAY_HOURS)
        return due - timedelta(days=max(days_needed, 1))
    return due - timedelta(days=1)


def _draft_task_end(entry: dict) -> date | None:
    due_raw = entry.get("due_at")
    if due_raw is None:
        return None
    if isinstance(due_raw, datetime):
        return due_raw.date()
    if isinstance(due_raw, date):
        return due_raw
    try:
        return datetime.fromisoformat(str(due_raw).replace("Z", "+00:00")).date()
    except ValueError:
        return None


def _draft_overlaps_period(entry: dict, period_start: date, period_end: date) -> bool:
    start = _derived_start_from_draft(entry)
    end = _draft_task_end(entry)
    if start is None and end is None:
        return False
    if start is None:
        start = end
    if end is None:
        end = start
    return start <= period_end and end >= period_start


def _tentative_hours(entry: dict, children: list[dict]) -> Decimal:
    if children:
        total = Decimal("0")
        for child in children:
            if child.get("estimated_hours") is not None:
                total += Decimal(str(child["estimated_hours"]))
        if total > 0:
            return total
    if entry.get("estimated_hours") is not None:
        return Decimal(str(entry["estimated_hours"]))
    return Decimal("0")


def _serialise_tentative_task(
    entry: dict,
    *,
    workflow_draft_id: int,
    period_start: date,
    project_summary: dict,
    children: list[dict] | None = None,
) -> dict:
    children = children or []
    subtask_dicts = [
        _serialise_tentative_task(
            child,
            workflow_draft_id=workflow_draft_id,
            period_start=period_start,
            project_summary=project_summary,
            children=[],
        )
        for child in children
    ]
    total_estimated = float(_tentative_hours(entry, children).quantize(Decimal("0.01")))
    derived_start = _derived_start_from_draft(entry)
    start_date = max(derived_start, period_start) if derived_start else None
    due_date = _draft_task_end(entry)
    client = project_summary.get("client")

    return {
        "id": None,
        "name": entry.get("name") or "",
        "task_type": entry.get("task_type"),
        "task_type_display": _TASK_TYPE_LABELS.get(entry.get("task_type") or "", ""),
        "complexity": entry.get("complexity"),
        "estimated_hours": (
            float(entry["estimated_hours"]) if entry.get("estimated_hours") is not None else None
        ),
        "start_at": start_date.isoformat() if start_date else None,
        "due_at": due_date.isoformat() if due_date else None,
        "status": "pending",
        "is_blocked": False,
        "block_frees_capacity": False,
        "project": (
            {"id": project_summary.get("id"), "name": project_summary.get("name")}
            if project_summary.get("id")
            else None
        ),
        "client": client,
        "assignee_id": entry.get("assignee_id"),
        "parent": None,
        "subtasks": subtask_dicts,
        "total_estimated_hours": total_estimated,
        "is_projected": False,
        "is_tentative": True,
        "draft_id": workflow_draft_id,
        "draft_task_id": entry.get("draft_id"),
    }


def fetch_pm_approved_planning_drafts():
    from ai_agents.models import WorkflowDraft

    return list(
        WorkflowDraft.objects.filter(
            workflow_type=WORKFLOW_TYPE_TASK_PLANNING,
            status=WorkflowDraft.Status.PM_APPROVED,
        )
        .select_related("pm_approved_by")
        .order_by("-pm_approved_at", "-id")
    )


def _build_pending_commitments(drafts, period_start: date, period_end: date) -> list[dict]:
    from ai_agents.services.task_planner import resolve_draft_task_assignee
    from project.models import Project

    commitments: list[dict] = []
    for draft in drafts:
        payload = draft.draft_payload or {}
        project_summary = payload.get("project") or {}
        tasks = [t for t in payload.get("tasks", []) if t.get("status") == "pending"]
        if not tasks:
            continue
        project = None
        if project_summary.get("id"):
            project = Project.objects.filter(pk=project_summary["id"]).first()

        total_hours = sum(float(t.get("estimated_hours") or 0) for t in tasks)
        impacted: dict[int, float] = defaultdict(float)
        for t in tasks:
            assignee = resolve_draft_task_assignee(t, project=project)
            if assignee and t.get("estimated_hours"):
                impacted[assignee.pk] += float(t["estimated_hours"])

        commitments.append(
            {
                "draft_id": draft.id,
                "plan_name": project_summary.get("name") or f"Draft {draft.id}",
                "project": project_summary,
                "task_count": len(tasks),
                "total_estimated_hours": round(total_hours, 2),
                "pm_approved_by": (
                    {
                        "id": draft.pm_approved_by_id,
                        "name": draft.pm_approved_by.name,
                    }
                    if draft.pm_approved_by_id
                    else None
                ),
                "pm_approved_at": (
                    draft.pm_approved_at.isoformat() if draft.pm_approved_at else None
                ),
                "impacted_member_ids": sorted(impacted.keys()),
            }
        )
    return commitments


def _attach_tentative_to_members(
    members: list[dict],
    user_ids: set[int],
    period_start: date,
    period_end: date,
    drafts,
    *,
    merge_utilization: bool = True,
) -> list[dict]:
    from ai_agents.services.task_planner import resolve_draft_task_assignee
    from project.models import Project

    tentative_hours_by_user: dict[int, Decimal] = defaultdict(lambda: Decimal("0"))
    tentative_by_user: dict[int, list[dict]] = {uid: [] for uid in user_ids}
    unscheduled_by_user: dict[int, list[dict]] = {uid: [] for uid in user_ids}

    for draft in drafts:
        payload = draft.draft_payload or {}
        project_summary = dict(payload.get("project") or {})
        project = None
        if project_summary.get("id"):
            project = (
                Project.objects.filter(pk=project_summary["id"])
                .select_related("client")
                .first()
            )
            if project and project.client_id:
                client = project.client
                project_summary["client"] = {"id": client.pk, "name": client.name}

        pending = [t for t in payload.get("tasks", []) if t.get("status") == "pending"]
        by_draft_id = {t["draft_id"]: t for t in pending}
        top_level = [t for t in pending if not t.get("parent_draft_id")]

        for entry in top_level:
            assignee = resolve_draft_task_assignee(entry, project=project)
            if not assignee or assignee.pk not in user_ids:
                continue
            children = [
                by_draft_id[cid]
                for cid in by_draft_id
                if by_draft_id[cid].get("parent_draft_id") == entry["draft_id"]
            ]
            serialized = _serialise_tentative_task(
                entry,
                workflow_draft_id=draft.id,
                period_start=period_start,
                project_summary=project_summary,
                children=children,
            )
            hours = Decimal(str(serialized.get("total_estimated_hours") or 0))
            has_dates = entry.get("due_at") or entry.get("start_at")
            if has_dates and _draft_overlaps_period(entry, period_start, period_end):
                tentative_by_user[assignee.pk].append(serialized)
                tentative_hours_by_user[assignee.pk] += hours
            elif not has_dates:
                unscheduled_by_user[assignee.pk].append(serialized)
                tentative_hours_by_user[assignee.pk] += hours

    for member in members:
        uid = member["user"]["id"]
        extra = tentative_hours_by_user.get(uid, Decimal("0"))
        member.setdefault("tentative_tasks", []).extend(tentative_by_user.get(uid, []))
        member["tasks"].extend(tentative_by_user.get(uid, []))
        member.setdefault("unscheduled_tasks", []).extend(
            unscheduled_by_user.get(uid, [])
        )
        if merge_utilization and extra > 0:
            period_hours = Decimal(str(member["capacity"]["period_hours"]))
            assigned = Decimal(str(member["capacity"]["estimated_assigned_hours"])) + extra
            pct = (
                (assigned / period_hours * Decimal("100")).quantize(Decimal("0.1"))
                if period_hours > 0
                else Decimal("0")
            )
            member["capacity"]["estimated_assigned_hours"] = float(
                assigned.quantize(Decimal("0.1"))
            )
            member["capacity"]["utilization_pct"] = float(pct)
            member["capacity"]["status"] = _status_from_pct(pct)
            member["capacity"]["tentative_hours"] = float(extra.quantize(Decimal("0.1")))

    return members


def _compute_utilisation(
    scheduled: list[Task],
    period_hours: Decimal,
) -> tuple[Decimal, Decimal, str]:
    """Return (assigned_hours, utilisation_pct, status_label)."""
    assigned = Decimal("0")
    for task in scheduled:
        assigned += _hours_for_utilisation(task)

    pct = (
        (assigned / period_hours * Decimal("100")).quantize(Decimal("0.1"))
        if period_hours > 0
        else Decimal("0")
    )
    return assigned, pct, _status_from_pct(pct)


def _member_dict(user, tasks: list[Task], period_start: date, period_end: date) -> dict:
    """Build the full per-member payload for the swimlane response."""
    weekly = Decimal(str(user.weekly_capacity_hours or 32))
    non_scout = Decimal(str(user.non_scout_weekly_hours or 0))
    effective = max(weekly - non_scout, Decimal("0"))

    working_days = _working_days(period_start, period_end)
    # period capacity = effective_weekly × (working_days / 5)
    period_hours = (
        effective * Decimal(str(working_days)) / Decimal("5")
    ).quantize(Decimal("0.1"))

    scheduled = [
        t for t in tasks
        if (t.due_at or t.start_at) and _task_overlaps_period(t, period_start, period_end)
    ]
    unscheduled = [t for t in tasks if not t.due_at and not t.start_at]

    assigned, pct, cap_status = _compute_utilisation(scheduled, period_hours)

    return {
        "user": {
            "id": user.pk,
            "name": user.name,
            "email": user.email,
            "role": user.role,
            "role_display": user.get_role_display(),
        },
        "capacity": {
            "weekly_hours": float(weekly),
            "non_scout_hours": float(non_scout),
            "effective_hours": float(effective),
            "period_hours": float(period_hours),
            "estimated_assigned_hours": float(assigned.quantize(Decimal("0.1"))),
            "utilization_pct": float(pct),
            "status": cap_status,
        },
        "tasks": [_serialise_task(t, period_start) for t in scheduled],
        "unscheduled_tasks": [_serialise_task(t, period_start) for t in unscheduled],
    }


def fetch_tasks_for_users(
    user_ids: set[int],
    period_start: date,
    period_end: date,
) -> dict[int, list[Task]]:
    """
    Fetch active tasks assigned to `user_ids` that may overlap the period,
    plus completely unscheduled tasks. Final overlap is applied in Python
    via `_task_overlaps_period` (handles synthetic start).

    Returns a mapping of {user_id: [Task, ...]}.
    """
    period_start_dt = timezone.make_aware(
        datetime.combine(period_start, datetime.min.time())
    )
    period_end_dt = timezone.make_aware(
        datetime.combine(period_end, datetime.max.time())
    )

    # Broad but bounded candidate set — avoids the old OR that matched almost everything.
    # True overlap is enforced later with synthetic-start-aware Python filtering.
    qs = (
        Task.objects.filter(
            assignee_id__in=user_ids,
            status__in=ACTIVE_STATUSES,
            parent__isnull=True,  # top-level tasks only; subtasks are rolled up
        )
        .filter(
            Q(start_at__isnull=True, due_at__isnull=True)  # unscheduled
            | (
                # Both dates set: standard range overlap
                Q(start_at__isnull=False, due_at__isnull=False)
                & Q(start_at__lte=period_end_dt)
                & Q(due_at__gte=period_start_dt)
            )
            | (
                # due_at only: include due inside period, or after period
                # (synthetic start may still reach back into the window)
                Q(start_at__isnull=True, due_at__isnull=False)
                & Q(due_at__gte=period_start_dt)
            )
            | (
                # start_at only: start on or before period end, and not far before
                Q(due_at__isnull=True, start_at__isnull=False)
                & Q(start_at__lte=period_end_dt)
                & Q(start_at__gte=period_start_dt)
            )
        )
        .select_related("project", "project__client", "parent")
        .prefetch_related(
            Prefetch(
                "subtasks",
                queryset=Task.objects.filter(
                    status__in=ACTIVE_STATUSES
                ).select_related("project", "project__client"),
                to_attr="_prefetched_subtasks",
            )
        )
    )

    tasks_by_user: dict[int, list[Task]] = {uid: [] for uid in user_ids}
    for task in qs:
        if task.assignee_id in tasks_by_user:
            tasks_by_user[task.assignee_id].append(task)
    return tasks_by_user


def _vertical_for_role(role: str) -> str:
    """Map a user role to a swimlane vertical key."""
    for vertical, roles in vertical_role_map().items():
        if role in roles:
            return vertical
    return "other"


def _build_client_groups(members: list[dict]) -> list[dict]:
    """Group scheduled/unscheduled tasks by client for client swimlane lanes."""
    buckets: dict[str, dict] = {}

    def _bucket_for(client: dict | None) -> dict:
        if client and client.get("id") is not None:
            key = str(client["id"])
            label = client.get("name") or "Unknown client"
            client_payload = client
        else:
            key = "none"
            label = "No client"
            client_payload = None
        if key not in buckets:
            buckets[key] = {
                "key": key,
                "label": label,
                "client": client_payload,
                "tasks": [],
                "unscheduled_tasks": [],
                "estimated_assigned_hours": 0.0,
                "member_ids": set(),
            }
        return buckets[key]

    for member in members:
        user_id = member["user"]["id"]
        for task in member["tasks"]:
            bucket = _bucket_for(task.get("client"))
            bucket["tasks"].append(task)
            bucket["estimated_assigned_hours"] += float(
                task.get("total_estimated_hours") or 0
            )
            bucket["member_ids"].add(user_id)
        for task in member["unscheduled_tasks"]:
            bucket = _bucket_for(task.get("client"))
            bucket["unscheduled_tasks"].append(task)
            bucket["member_ids"].add(user_id)

    groups = []
    for bucket in buckets.values():
        groups.append(
            {
                "key": bucket["key"],
                "label": bucket["label"],
                "client": bucket["client"],
                "tasks": bucket["tasks"],
                "unscheduled_tasks": bucket["unscheduled_tasks"],
                "estimated_assigned_hours": round(bucket["estimated_assigned_hours"], 1),
                "member_ids": sorted(bucket["member_ids"]),
            }
        )
    groups.sort(key=lambda g: g["estimated_assigned_hours"], reverse=True)
    return groups


def _build_vertical_groups(members: list[dict]) -> list[dict]:
    """Group person lanes by role-derived vertical."""
    buckets: dict[str, dict] = defaultdict(
        lambda: {"members": [], "estimated_assigned_hours": 0.0}
    )

    for member in members:
        vertical = _vertical_for_role(member["user"]["role"])
        buckets[vertical]["members"].append(member)
        buckets[vertical]["estimated_assigned_hours"] += member["capacity"][
            "estimated_assigned_hours"
        ]

    groups = []
    for key, bucket in buckets.items():
        groups.append(
            {
                "key": key,
                "label": _VERTICAL_LABELS.get(key, key.title()),
                "vertical": key,
                "members": bucket["members"],
                "estimated_assigned_hours": round(bucket["estimated_assigned_hours"], 1),
            }
        )
    groups.sort(key=lambda g: g["estimated_assigned_hours"], reverse=True)
    return groups


def _serialise_pipeline_item(opp: Opportunity, share: Decimal) -> dict:
    """Serialise an Opportunity as a pipeline bar for the swimlane."""
    client = getattr(opp, "client", None)
    target = _to_date(opp.target_date)
    total = Decimal(str(opp.estimated_project_hours or 0))
    return {
        "id": opp.pk,
        "name": opp.title,
        "opportunity_code": opp.full_code,
        "status": opp.status,
        "estimated_hours": float(share.quantize(Decimal("0.1"))),
        "total_estimated_hours": float(total.quantize(Decimal("0.1"))),
        "target_date": target.isoformat() if target else None,
        "client": (
            {"id": client.pk, "name": client.name}
            if client is not None
            else None
        ),
        "is_pipeline": True,
        "is_projected": False,
    }


def fetch_pipeline_opportunities(
    period_start: date,
    period_end: date,
) -> list[Opportunity]:
    """
    QUALIFIED / PROPOSAL_REQUESTED opportunities with estimated hours.

    Included when target_date is null or falls within [period_start, period_end].
    """
    return list(
        Opportunity.objects.filter(
            status__in=[
                OpportunityStatusChoices.QUALIFIED,
                OpportunityStatusChoices.PROPOSAL_REQUESTED,
            ],
            estimated_project_hours__isnull=False,
            estimated_project_hours__gt=0,
        )
        .filter(Q(target_date__isnull=True) | Q(
            target_date__gte=period_start,
            target_date__lte=period_end,
        ))
        .select_related("client")
        .prefetch_related("stakeholders")
        .order_by("target_date", "id")
    )


def _attach_pipeline_to_members(
    members: list[dict],
    user_ids: set[int],
    period_start: date,
    period_end: date,
) -> tuple[list[dict], list[dict], Decimal]:
    """
    Attach pipeline_tasks + what-if capacity fields to each member.

    Returns (members, unassigned_pipeline, total_pipeline_hours_on_lanes).
    """
    opportunities = fetch_pipeline_opportunities(period_start, period_end)
    pipeline_by_user: dict[int, list[dict]] = {uid: [] for uid in user_ids}
    pipeline_hours_by_user: dict[int, Decimal] = defaultdict(lambda: Decimal("0"))
    unassigned: list[dict] = []
    total_pipeline = Decimal("0")

    for opp in opportunities:
        total = Decimal(str(opp.estimated_project_hours))
        stakeholder_ids = [
            s.pk for s in opp.stakeholders.all() if s.pk in user_ids
        ]
        if not stakeholder_ids:
            unassigned.append(_serialise_pipeline_item(opp, total))
            continue

        share = (total / Decimal(str(len(stakeholder_ids)))).quantize(Decimal("0.1"))
        item = _serialise_pipeline_item(opp, share)
        for uid in stakeholder_ids:
            pipeline_by_user[uid].append(item)
            pipeline_hours_by_user[uid] += share
            total_pipeline += share

    for member in members:
        uid = member["user"]["id"]
        pipe_hours = pipeline_hours_by_user.get(uid, Decimal("0"))
        period_hours = Decimal(str(member["capacity"]["period_hours"]))
        assigned = Decimal(str(member["capacity"]["estimated_assigned_hours"]))
        with_pipeline = assigned + pipe_hours
        pct_with = (
            (with_pipeline / period_hours * Decimal("100")).quantize(Decimal("0.1"))
            if period_hours > 0
            else Decimal("0")
        )
        member["pipeline_tasks"] = pipeline_by_user.get(uid, [])
        member["capacity"]["pipeline_hours"] = float(pipe_hours.quantize(Decimal("0.1")))
        member["capacity"]["utilization_with_pipeline_pct"] = float(pct_with)
        member["capacity"]["status_with_pipeline"] = _status_from_pct(pct_with)

    return members, unassigned, total_pipeline


def build_team_swimlane(
    users: list,
    period_start: date,
    period_end: date,
    sort_by: str = "utilization",
    group_by: str = "person",
    include_pipeline: bool = False,
    include_tentative: bool = True,
) -> dict:
    """
    Build the full team-swimlane payload.

    Parameters
    ----------
    users            : list of User instances (already filtered by role / user_ids)
    period_start     : inclusive start date
    period_end       : inclusive end date
    sort_by          : "utilization" | "name" | "role"
    group_by         : "person" | "client" | "vertical"
    include_pipeline : when True, attach pipeline Opportunities as what-if bars
    include_tentative : when True, attach pm_approved draft tasks and count hours

    Returns
    -------
    dict with keys: period, members, summary, and groups when group_by != person
    """
    if group_by not in {"person", "client", "vertical"}:
        group_by = "person"
    if sort_by not in {"utilization", "name", "role"}:
        sort_by = "utilization"

    user_ids = {u.pk for u in users}
    tasks_by_user = fetch_tasks_for_users(user_ids, period_start, period_end)

    members = [
        _member_dict(user, tasks_by_user[user.pk], period_start, period_end)
        for user in users
    ]

    pending_commitments: list[dict] = []
    if include_tentative:
        drafts = fetch_pm_approved_planning_drafts()
        pending_commitments = _build_pending_commitments(
            drafts, period_start, period_end
        )
        _attach_tentative_to_members(
            members,
            user_ids,
            period_start,
            period_end,
            drafts,
            merge_utilization=True,
        )

    unassigned_pipeline: list[dict] = []
    total_pipeline_hours = Decimal("0")
    if include_pipeline:
        members, unassigned_pipeline, total_pipeline_hours = _attach_pipeline_to_members(
            members, user_ids, period_start, period_end
        )

    # Sort person lanes (active utilisation — unchanged by pipeline)
    if sort_by == "utilization":
        members.sort(key=lambda m: m["capacity"]["utilization_pct"], reverse=True)
    elif sort_by == "name":
        members.sort(key=lambda m: m["user"]["name"].lower())
    elif sort_by == "role":
        members.sort(key=lambda m: m["user"]["role"])

    # Summary (always person-based capacity)
    total_capacity = sum(m["capacity"]["period_hours"] for m in members)
    total_assigned = sum(m["capacity"]["estimated_assigned_hours"] for m in members)
    overall_pct = (
        round(total_assigned / total_capacity * 100, 1) if total_capacity else 0.0
    )

    status_counts = {
        "count_overloaded": 0,
        "count_heavy": 0,
        "count_optimal": 0,
        "count_under": 0,
    }
    for m in members:
        key = f"count_{m['capacity']['status']}"
        if key in status_counts:
            status_counts[key] += 1

    summary = {
        "total_capacity_hours": round(total_capacity, 1),
        "total_assigned_hours": round(total_assigned, 1),
        "overall_utilization_pct": overall_pct,
        **status_counts,
    }

    if include_pipeline:
        count_overloaded_with_pipeline = sum(
            1
            for m in members
            if m["capacity"].get("status_with_pipeline") == "overloaded"
        )
        summary["include_pipeline"] = True
        summary["total_pipeline_hours"] = float(
            total_pipeline_hours.quantize(Decimal("0.1"))
        )
        summary["count_overloaded_with_pipeline"] = count_overloaded_with_pipeline
        summary["unassigned_pipeline"] = unassigned_pipeline

    payload = {
        "period": {
            "start_date": period_start.isoformat(),
            "end_date": period_end.isoformat(),
            "working_days": _working_days(period_start, period_end),
        },
        "group_by": group_by,
        "sort_by": sort_by,
        "members": members,
        "summary": summary,
    }

    if include_tentative:
        payload["include_tentative"] = True
        payload["pending_commitments"] = pending_commitments

    if group_by == "client":
        payload["groups"] = _build_client_groups(members)
    elif group_by == "vertical":
        payload["groups"] = _build_vertical_groups(members)

    return payload


def summarize_user_workload(user, period_start: date, period_end: date) -> dict:
    """
    Single-user load vs capacity for a period.

    Used by WeeklyAgendaService._get_workload_summary (Throttle B9).
    Reuses the same task fetch and utilisation rules as the swimlane.
    """
    weekly = Decimal(str(getattr(user, "weekly_capacity_hours", None) or 32))
    non_scout = Decimal(str(getattr(user, "non_scout_weekly_hours", None) or 0))
    capacity = max(weekly - non_scout, Decimal("0"))

    tasks = fetch_tasks_for_users({user.pk}, period_start, period_end).get(user.pk, [])
    scheduled = [
        t
        for t in tasks
        if (t.due_at or t.start_at)
        and _task_overlaps_period(t, period_start, period_end)
    ]

    estimated = Decimal("0")
    hours_by_day: dict[date, Decimal] = defaultdict(lambda: Decimal("0"))
    for task in scheduled:
        hours = _hours_for_utilisation(task)
        estimated += hours
        due = _to_date(task.due_at)
        if due is not None and period_start <= due <= period_end and hours > 0:
            hours_by_day[due] += hours

    utilization_pct = (
        (estimated / capacity * Decimal("100")).quantize(Decimal("0.1"))
        if capacity > 0
        else Decimal("0")
    )
    available = max(capacity - estimated, Decimal("0")).quantize(Decimal("0.1"))
    over = max(estimated - capacity, Decimal("0")).quantize(Decimal("0.1"))

    heaviest_day = None
    if hours_by_day:
        heavy_date, heavy_hours = max(hours_by_day.items(), key=lambda item: item[1])
        heaviest_day = {
            "date": heavy_date.isoformat(),
            "hours": float(heavy_hours.quantize(Decimal("0.1"))),
        }

    return {
        "period_start": period_start.isoformat(),
        "period_end": period_end.isoformat(),
        "estimated_hours": float(estimated.quantize(Decimal("0.1"))),
        "capacity_hours": float(capacity.quantize(Decimal("0.1"))),
        "weekly_capacity_hours": float(weekly.quantize(Decimal("0.1"))),
        "non_scout_hours": float(non_scout.quantize(Decimal("0.1"))),
        "utilization_pct": float(utilization_pct),
        "available_hours": float(available),
        "over_capacity_hours": float(over),
        "status": _status_from_pct(utilization_pct),
        "heaviest_day": heaviest_day,
    }
