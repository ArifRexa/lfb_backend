"""
Staff hours lookup from Scout TimeTracker records.

Scout is the time-tracking system. This tool answers "how many hours have I
logged?" from `project.TimeTracker` — not Task.timer_elapsed, and not an
external timesheet.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Type

from asgiref.sync import sync_to_async
from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field

from ai_agents.reporting.pipeline.period_utils import parse_period
from ai_agents.tools._scope import get_acting_user, is_client
from ai_agents.tools.team_tools import resolve_staff_user


def _hours(duration: Optional[timedelta]) -> float:
    if not duration:
        return 0.0
    return round(duration.total_seconds() / 3600, 2)


def _parse_iso_date(value: Optional[str]) -> Optional[str]:
    if not value:
        return None
    try:
        datetime.strptime(value, "%Y-%m-%d")
    except (TypeError, ValueError):
        return None
    return value


def _resolve_range(
    period: str,
    from_date: Optional[str],
    to_date: Optional[str],
) -> tuple[str, str] | dict[str, Any]:
    start = _parse_iso_date(from_date)
    end = _parse_iso_date(to_date)
    if from_date and start is None:
        return {"error": f"from_date must be YYYY-MM-DD, got {from_date!r}."}
    if to_date and end is None:
        return {"error": f"to_date must be YYYY-MM-DD, got {to_date!r}."}
    if start and end:
        if start > end:
            return {"error": "from_date cannot be after to_date."}
        return start, end
    period_start, period_end = parse_period(period)
    return start or period_start, end or period_end


class GetLoggedHoursInput(BaseModel):
    period: str = Field(
        default="last week",
        description=(
            "Natural-language period. Supports 'last week', 'this week', "
            "'this month', 'last month', 'last 7 days', 'last 30 days', "
            "'this quarter', 'ytd'. Ignored when both from_date and to_date "
            "are set."
        ),
    )
    from_date: Optional[str] = Field(
        default=None,
        description="Inclusive start date YYYY-MM-DD. Overrides period start when set.",
    )
    to_date: Optional[str] = Field(
        default=None,
        description="Inclusive end date YYYY-MM-DD. Overrides period end when set.",
    )
    user_id: Optional[int] = Field(
        default=None,
        description="Staff user id. Omit for the acting user ('I' / 'my hours').",
    )
    user_name: Optional[str] = Field(
        default=None,
        description="Staff member name. Omit for the acting user.",
    )
    email: Optional[str] = Field(
        default=None,
        description="Staff member email. Omit for the acting user.",
    )
    task_id: Optional[int] = Field(
        default=None,
        description="If set, only hours logged on this task.",
    )
    project_id: Optional[int] = Field(
        default=None,
        description="If set, only hours logged on tasks in this project.",
    )


class GetLoggedHoursTool(BaseTool):
    """Read-only TimeTracker hours for a person, optional task/project, and date range."""

    name: str = "get_logged_hours"
    description: str = (
        "Return hours logged in Scout (TimeTracker) for a person on tasks/projects. "
        "Scout IS the time-tracking system — always use this for 'how many hours "
        "have I/someone logged', including last week. Defaults to the acting user "
        "when they say I/my/me, even if they are an admin or PM. Pass user_name "
        "or email for another staff member. Optional task_id / project_id. "
        "Returns total hours plus breakdown by day and by task/project. "
        "Running timers are listed but their unstopped time is not in the total."
    )
    args_schema: Type[BaseModel] = GetLoggedHoursInput

    def _run(
        self,
        period: str = "last week",
        from_date: Optional[str] = None,
        to_date: Optional[str] = None,
        user_id: Optional[int] = None,
        user_name: Optional[str] = None,
        email: Optional[str] = None,
        task_id: Optional[int] = None,
        project_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        return self._get_sync(
            period=period,
            from_date=from_date,
            to_date=to_date,
            user_id=user_id,
            user_name=user_name,
            email=email,
            task_id=task_id,
            project_id=project_id,
        )

    async def _arun(
        self,
        period: str = "last week",
        from_date: Optional[str] = None,
        to_date: Optional[str] = None,
        user_id: Optional[int] = None,
        user_name: Optional[str] = None,
        email: Optional[str] = None,
        task_id: Optional[int] = None,
        project_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        return await sync_to_async(self._get_sync)(
            period=period,
            from_date=from_date,
            to_date=to_date,
            user_id=user_id,
            user_name=user_name,
            email=email,
            task_id=task_id,
            project_id=project_id,
        )

    def _get_sync(
        self,
        period: str = "last week",
        from_date: Optional[str] = None,
        to_date: Optional[str] = None,
        user_id: Optional[int] = None,
        user_name: Optional[str] = None,
        email: Optional[str] = None,
        task_id: Optional[int] = None,
        project_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        if is_client():
            return {
                "error": "Logged-hours lookup is for LFB staff only.",
                "success": False,
            }

        acting = get_acting_user()
        if acting is None:
            return {"error": "No acting user in context.", "success": False}

        if user_id is not None or user_name or email:
            user, error, candidates = resolve_staff_user(
                user_id=user_id, user_name=user_name, email=email
            )
            if error:
                result: Dict[str, Any] = {"error": error, "success": False}
                if candidates:
                    result["candidates"] = candidates
                return result
        else:
            user = acting

        date_range = _resolve_range(period, from_date, to_date)
        if isinstance(date_range, dict):
            date_range["success"] = False
            return date_range
        start, end = date_range

        from project.models import TimeTracker

        qs = TimeTracker.objects.filter(
            user_id=user.id,
            date__range=(start, end),
        ).select_related("task", "task__project", "user")
        if task_id is not None:
            qs = qs.filter(task_id=task_id)
        if project_id is not None:
            qs = qs.filter(task__project_id=project_id)

        entries = list(qs.order_by("date", "id"))
        total = timedelta()
        by_day_dur: dict[str, timedelta] = defaultdict(timedelta)
        by_task_dur: dict[int, dict[str, Any]] = {}
        running: List[Dict[str, Any]] = []

        for entry in entries:
            duration = entry.total_duration or timedelta()
            total += duration
            day_key = str(entry.date)
            by_day_dur[day_key] += duration

            task = entry.task
            project = getattr(task, "project", None) if task else None
            task_key = task.id if task else 0
            bucket = by_task_dur.setdefault(
                task_key,
                {
                    "task_id": task.id if task else None,
                    "task_name": task.name if task else None,
                    "project_id": project.id if project else None,
                    "project_name": project.name if project else None,
                    "duration": timedelta(),
                },
            )
            bucket["duration"] += duration

            if entry.is_active:
                running.append(
                    {
                        "task_id": task.id if task else None,
                        "task_name": task.name if task else None,
                        "date": str(entry.date),
                        "started_at": (
                            entry.started_at.isoformat() if entry.started_at else None
                        ),
                        "note": (
                            "Timer is still running. Unstopped time is not "
                            "included in hours_logged."
                        ),
                    }
                )

        by_day = [
            {"date": day, "hours": _hours(duration)}
            for day, duration in sorted(by_day_dur.items())
        ]
        by_task = []
        for bucket in by_task_dur.values():
            duration = bucket.pop("duration")
            bucket["hours"] = _hours(duration)
            by_task.append(bucket)
        by_task.sort(key=lambda row: row["hours"], reverse=True)

        return {
            "success": True,
            "period": f"{start} to {end}",
            "from_date": start,
            "to_date": end,
            "user": {
                "id": user.id,
                "name": user.name,
                "email": user.email,
            },
            "hours_logged": _hours(total),
            "entry_count": len(entries),
            "by_day": by_day,
            "by_task": by_task,
            "running_timers": running,
            "source": "TimeTracker",
        }
