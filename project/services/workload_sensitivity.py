"""
Throttle B20 / A14 — workload sensitivity analysis and recommendations.

Computes over-target members and ranked reassign, reschedule, and split moves
for Bravo / POST /api/v1/project/workload/analyze/.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any

RESCHEDULE_SHIFT_DAYS = 7
SPLIT_MIN_HOURS = Decimal("12")

from project.constants import TaskTypeChoices
from project.models import Task
from project.services.task_routing import DESIGNER_ROLES, TASK_TYPE_ROLE_MAP
from project.services.workload import (
    ACTIVE_STATUSES,
    build_team_swimlane,
    fetch_tasks_for_users,
    _hours_for_utilisation,
    _is_capacity_free,
    _task_overlaps_period,
)
from user.models import User

MAX_CANDIDATES_PER_TASK = 3


def _roles_for_task_type(task_type: str | None) -> list[str]:
    if task_type == TaskTypeChoices.DESIGN:
        return list(DESIGNER_ROLES)
    roles = TASK_TYPE_ROLE_MAP.get(task_type or "")
    return list(roles) if roles else []


def _member_util_pct(member: dict, *, include_pipeline: bool) -> float:
    cap = member["capacity"]
    if include_pipeline:
        return float(cap.get("utilization_with_pipeline_pct", cap["utilization_pct"]))
    return float(cap["utilization_pct"])


def _pct_from_hours(
    assigned: Decimal,
    period_hours: Decimal,
    pipeline_hours: Decimal,
    *,
    include_pipeline: bool,
) -> Decimal:
    if period_hours <= 0:
        return Decimal("0")
    total = assigned + (pipeline_hours if include_pipeline else Decimal("0"))
    return (total / period_hours * Decimal("100")).quantize(Decimal("0.1"))


def _task_moveable(
    task: Task,
    period_start: date,
    period_end: date,
) -> tuple[bool, str | None]:
    if not task.assignee_id:
        return False, "unassigned"
    if task.status not in ACTIVE_STATUSES:
        return False, "inactive_status"
    if task.parent_id:
        return False, "subtask_not_top_level"
    if not ((task.due_at or task.start_at) and _task_overlaps_period(task, period_start, period_end)):
        return False, "not_scheduled_in_period"
    if _is_capacity_free(task):
        return False, "capacity_free_blocked"
    hours = _hours_for_utilisation(task)
    if hours <= 0:
        return False, "zero_utilization_hours"
    return True, None


def _build_assigned_map(
    members: list[dict],
    tasks_by_user: dict[int, list[Task]],
    period_start: date,
    period_end: date,
) -> dict[int, Decimal]:
    assigned: dict[int, Decimal] = {}
    for member in members:
        uid = member["user"]["id"]
        scheduled = [
            t
            for t in tasks_by_user.get(uid, [])
            if (t.due_at or t.start_at) and _task_overlaps_period(t, period_start, period_end)
        ]
        total = Decimal("0")
        for task in scheduled:
            total += _hours_for_utilisation(task)
        assigned[uid] = total
    return assigned


def _simulate_move_metrics(
    *,
    assigned: dict[int, Decimal],
    period_hours: dict[int, Decimal],
    pipeline_hours: dict[int, Decimal],
    include_pipeline: bool,
    target: Decimal,
    from_user_id: int,
    to_user_id: int,
    hours: Decimal,
    team_user_ids: set[int],
) -> tuple[Decimal, int, dict[int, dict[str, float]]]:
    sim = dict(assigned)
    sim[from_user_id] = max(sim.get(from_user_id, Decimal("0")) - hours, Decimal("0"))
    sim[to_user_id] = sim.get(to_user_id, Decimal("0")) + hours

    impact: dict[int, dict[str, float]] = {}
    pcts: dict[int, Decimal] = {}
    for uid in team_user_ids:
        before = _pct_from_hours(
            assigned.get(uid, Decimal("0")),
            period_hours[uid],
            pipeline_hours.get(uid, Decimal("0")),
            include_pipeline=include_pipeline,
        )
        after = _pct_from_hours(
            sim.get(uid, Decimal("0")),
            period_hours[uid],
            pipeline_hours.get(uid, Decimal("0")),
            include_pipeline=include_pipeline,
        )
        pcts[uid] = after
        if uid in (from_user_id, to_user_id):
            impact[str(uid)] = {
                "before_pct": float(before),
                "after_pct": float(after),
            }

    max_util = max(pcts.values()) if pcts else Decimal("0")
    over_count = sum(1 for uid in team_user_ids if pcts[uid] > target)
    return max_util, over_count, impact


def _simulate_hours_removed(
    *,
    assigned: dict[int, Decimal],
    period_hours: dict[int, Decimal],
    pipeline_hours: dict[int, Decimal],
    include_pipeline: bool,
    target: Decimal,
    user_id: int,
    hours: Decimal,
    team_user_ids: set[int],
) -> tuple[Decimal, int, dict[str, dict[str, float]]]:
    """Simulate removing hours from one user in the period (reschedule/split)."""
    sim = dict(assigned)
    sim[user_id] = max(sim.get(user_id, Decimal("0")) - hours, Decimal("0"))
    impact: dict[str, dict[str, float]] = {}
    pcts: dict[int, Decimal] = {}
    for uid in team_user_ids:
        before = _pct_from_hours(
            assigned.get(uid, Decimal("0")),
            period_hours[uid],
            pipeline_hours.get(uid, Decimal("0")),
            include_pipeline=include_pipeline,
        )
        after = _pct_from_hours(
            sim.get(uid, Decimal("0")),
            period_hours[uid],
            pipeline_hours.get(uid, Decimal("0")),
            include_pipeline=include_pipeline,
        )
        pcts[uid] = after
        if uid == user_id:
            impact[str(uid)] = {
                "before_pct": float(before),
                "after_pct": float(after),
            }
    max_util = max(pcts.values()) if pcts else Decimal("0")
    over_count = sum(1 for uid in team_user_ids if pcts[uid] > target)
    return max_util, over_count, impact


def _recommendation_id(move: dict[str, Any]) -> str:
    mt = move["move_type"]
    tid = move["task_id"]
    if mt == "reassign":
        return f"reassign:{tid}:to:{move['to_user_id']}"
    if mt == "reschedule":
        return f"reschedule:{tid}:shift:{move.get('shift_days', RESCHEDULE_SHIFT_DAYS)}"
    if mt == "split":
        return f"split:{tid}:p1:{move.get('phase1_hours')}:p2:{move.get('phase2_hours')}"
    return f"{mt}:{tid}"


def analyze_workload_sensitivity(
    *,
    users: list[User],
    period_start: date,
    period_end: date,
    target_utilization_pct: float,
    include_pipeline: bool = False,
    include_tentative: bool = True,
) -> dict[str, Any]:
    target = Decimal(str(target_utilization_pct))
    swimlane = build_team_swimlane(
        users=users,
        period_start=period_start,
        period_end=period_end,
        sort_by="utilization",
        group_by="person",
        include_pipeline=include_pipeline,
        include_tentative=include_tentative,
    )
    members = swimlane["members"]
    user_ids = {u.pk for u in users}
    tasks_by_user = fetch_tasks_for_users(user_ids, period_start, period_end)

    period_hours = {
        m["user"]["id"]: Decimal(str(m["capacity"]["period_hours"])) for m in members
    }
    pipeline_hours = {
        m["user"]["id"]: Decimal(str(m["capacity"].get("pipeline_hours", 0)))
        for m in members
    }
    assigned = _build_assigned_map(members, tasks_by_user, period_start, period_end)

    members_over_target = []
    for member in members:
        util = _member_util_pct(member, include_pipeline=include_pipeline)
        if util > float(target):
            members_over_target.append(
                {
                    "user": member["user"],
                    "utilization_pct": member["capacity"]["utilization_pct"],
                    "utilization_used_pct": util,
                    "capacity": {
                        "period_hours": member["capacity"]["period_hours"],
                        "estimated_assigned_hours": member["capacity"][
                            "estimated_assigned_hours"
                        ],
                    },
                }
            )

    moveable_tasks: list[dict[str, Any]] = []
    task_rows: dict[int, Task] = {}
    for uid, tasks in tasks_by_user.items():
        for task in tasks:
            moveable, reason = _task_moveable(task, period_start, period_end)
            hours = float(_hours_for_utilisation(task)) if moveable else None
            moveable_tasks.append(
                {
                    "task_id": task.pk,
                    "name": task.name,
                    "assignee_id": task.assignee_id,
                    "estimated_hours": float(task.estimated_hours)
                    if task.estimated_hours
                    else None,
                    "moveable": moveable,
                    "ineligible_reason": reason,
                    "utilization_hours": hours,
                }
            )
            task_rows[task.pk] = task

    over_ids = {m["user"]["id"] for m in members_over_target}
    raw_moves: list[dict[str, Any]] = []

    for member in members_over_target:
        from_id = member["user"]["id"]
        for task in tasks_by_user.get(from_id, []):
            moveable, _ = _task_moveable(task, period_start, period_end)
            if not moveable:
                continue
            hours = _hours_for_utilisation(task)
            roles = _roles_for_task_type(task.task_type)
            candidate_qs = User.objects.filter(
                pk__in=user_ids,
                is_active=True,
            ).exclude(pk=from_id)
            if roles:
                candidate_qs = candidate_qs.filter(role__in=roles)
            candidates = list(candidate_qs.order_by("id")[:20])

            scored: list[tuple[tuple, dict]] = []
            for candidate in candidates:
                max_util, over_count, impact = _simulate_move_metrics(
                    assigned=assigned,
                    period_hours=period_hours,
                    pipeline_hours=pipeline_hours,
                    include_pipeline=include_pipeline,
                    target=target,
                    from_user_id=from_id,
                    to_user_id=candidate.pk,
                    hours=hours,
                    team_user_ids=user_ids,
                )
                to_after = impact.get(str(candidate.pk), {}).get("after_pct", 100.0)
                if to_after > float(target):
                    continue
                sort_key = (max_util, over_count, task.pk)
                scored.append(
                    (
                        sort_key,
                        {
                            "move_type": "reassign",
                            "task_id": task.pk,
                            "from_user_id": from_id,
                            "to_user_id": candidate.pk,
                            "hours": float(hours),
                            "impact": impact,
                            "_sort": sort_key,
                        },
                    )
                )
            scored.sort(key=lambda item: (item[0][0], item[0][1], item[0][2]))
            for _, move in scored[:MAX_CANDIDATES_PER_TASK]:
                raw_moves.append(move)

            max_util, over_count, impact = _simulate_hours_removed(
                assigned=assigned,
                period_hours=period_hours,
                pipeline_hours=pipeline_hours,
                include_pipeline=include_pipeline,
                target=target,
                user_id=from_id,
                hours=hours,
                team_user_ids=user_ids,
            )
            if float(impact.get(str(from_id), {}).get("after_pct", 100)) <= float(target):
                raw_moves.append(
                    {
                        "move_type": "reschedule",
                        "task_id": task.pk,
                        "task_name": task.name,
                        "from_user_id": from_id,
                        "shift_days": RESCHEDULE_SHIFT_DAYS,
                        "hours": float(hours),
                        "impact": impact,
                        "summary": (
                            f"Push '{task.name}' ({float(hours):.0f}h) by "
                            f"{RESCHEDULE_SHIFT_DAYS} days"
                        ),
                        "_sort": (max_util, over_count, task.pk),
                    }
                )

            if hours >= SPLIT_MIN_HOURS:
                half = (hours / Decimal("2")).quantize(Decimal("0.01"))
                max_util, over_count, impact = _simulate_hours_removed(
                    assigned=assigned,
                    period_hours=period_hours,
                    pipeline_hours=pipeline_hours,
                    include_pipeline=include_pipeline,
                    target=target,
                    user_id=from_id,
                    hours=half,
                    team_user_ids=user_ids,
                )
                if float(impact.get(str(from_id), {}).get("after_pct", 100)) <= float(
                    target
                ):
                    raw_moves.append(
                        {
                            "move_type": "split",
                            "task_id": task.pk,
                            "task_name": task.name,
                            "from_user_id": from_id,
                            "phase1_hours": float(half),
                            "phase2_hours": float(hours - half),
                            "hours": float(hours),
                            "impact": impact,
                            "summary": (
                                f"Split '{task.name}' ({float(hours):.0f}h) into two "
                                f"{float(half):.0f}h phases"
                            ),
                            "_sort": (max_util, over_count, task.pk + 1),
                        }
                    )

    raw_moves.sort(key=lambda m: (m["_sort"][0], m["_sort"][1], m["_sort"][2]))
    moves = []
    for rank, move in enumerate(raw_moves, start=1):
        payload = {k: v for k, v in move.items() if k != "_sort"}
        payload["rank"] = rank
        payload["recommendation_id"] = _recommendation_id(payload)
        moves.append(payload)

    return {
        "period": swimlane["period"],
        "target_utilization_pct": float(target),
        "include_pipeline": include_pipeline,
        "members_over_target": members_over_target,
        "moveable_tasks": moveable_tasks,
        "moves": moves,
        "recommendations": moves,
        "summary": {
            "over_target_count": len(members_over_target),
            "moveable_count": sum(1 for t in moveable_tasks if t["moveable"]),
            "recommendation_count": len(moves),
        },
        "limitations": [],
    }
