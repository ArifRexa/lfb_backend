"""
GetProjectTimelineTool — proportional progress for the client portal.

Spec §3.3: "Day 42 of 90" not just "in production". Phase markers:
  Design → Approval → Production → QC → Shipping → Delivered

Current phase is highlighted; upcoming milestones carry estimated dates.
Delays expose both the original date AND the revised date.

We derive the phase from the project's current `status` — no new schema,
no new field. The status → phase map is explicit so Bravo can always
say "you're in the approval phase" even when internal status labels
drift. Day counts use `start_date` (or `pending_at` fallback) and
`est_end_date` (or `desired_due_date`).
"""

from __future__ import annotations

import logging
from datetime import date, timedelta
from typing import Any, Dict, List, Optional, Type

from asgiref.sync import sync_to_async
from django.utils import timezone
from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field

from ai_agents.tools._scope import client_owns, get_acting_user, is_client

logger = logging.getLogger(__name__)


# Client-facing phase labels. Ordered.
PHASES: tuple[str, ...] = (
    "design",
    "approval",
    "production",
    "qc",
    "shipping",
    "delivered",
)


# Map Project.status → client-facing phase. Internal statuses like "pending"
# and "owner_approved" show as "design" (pre-production work).
_STATUS_TO_PHASE: Dict[str, str] = {
    "pending": "design",
    "owner_approved": "design",
    "in_progress": "design",
    "on_hold": "design",
    "review": "approval",
    "revision": "approval",
    "approved": "production",
    "billable": "delivered",
    "billed": "delivered",
    "paid": "delivered",
    "completed": "delivered",
}


# Map Task.production_stage → client-facing phase (higher fidelity than
# project status when a production task is active).
_PRODUCTION_STAGE_TO_PHASE: Dict[str, str] = {
    "not_started": "production",
    "out_for_vendor_quote": "production",
    "in_design": "design",
    "awaiting_client_review": "approval",
    "in_production": "production",
    "complete_in_hands": "shipping",
    "ready_to_bill": "delivered",
    "billed": "delivered",
}


def _derive_phase(project) -> str:
    """Best-guess client-facing phase for a project.

    Production-stage on an in-flight task beats project status because it
    describes *where in the pipeline* the work physically is.
    """
    # Try the latest non-completed production task first
    try:
        task = (
            project.tasks.exclude(production_stage="")
            .exclude(status__in=["completed", "cancelled", "archived"])
            .order_by("-production_stage_updated_at")
            .first()
        )
        if task is not None and task.production_stage in _PRODUCTION_STAGE_TO_PHASE:
            return _PRODUCTION_STAGE_TO_PHASE[task.production_stage]
    except Exception:
        pass

    return _STATUS_TO_PHASE.get(project.status, "design")


def _day_x_of_y(start: Optional[date], end: Optional[date]) -> Optional[Dict[str, int]]:
    """Return a `{day, total}` dict or None if dates are insufficient."""
    if not start or not end or end < start:
        return None
    total = (end - start).days + 1
    today = timezone.localdate()
    elapsed = (today - start).days + 1
    if elapsed < 0:
        elapsed = 0
    if elapsed > total:
        elapsed = total
    return {"day": elapsed, "total": total}


class GetProjectTimelineInput(BaseModel):
    project_id: int = Field(description="Project to build the timeline for")


class GetProjectTimelineTool(BaseTool):
    name: str = "get_project_timeline"
    description: str = (
        "Return the client-facing timeline for a project: current phase, "
        "Day X of Y progress, the ordered list of phases, and original vs "
        "revised dates when a delay has shifted the deadline. Use when the "
        "client asks about status — prefer this over raw status strings."
    )
    args_schema: Type[BaseModel] = GetProjectTimelineInput

    def _run(self, project_id: int) -> Dict[str, Any]:
        from project.models import Project

        caller = get_acting_user()
        project = (
            Project.objects.filter(id=project_id)
            .prefetch_related("tasks")
            .first()
        )
        if project is None:
            return {"error": f"Project {project_id} not found.", "success": False}

        if is_client(caller):
            denied = client_owns(project, client_path="client")
            if denied:
                return {"error": denied, "success": False}

        phase = _derive_phase(project)
        start = project.start_date or (
            project.pending_at.date() if project.pending_at else None
        )
        original_end = project.desired_due_date
        revised_end = project.est_end_date or project.desired_due_date

        progress = _day_x_of_y(start, revised_end)

        delayed = bool(
            original_end and revised_end and revised_end > original_end
        )

        # Build phase breadcrumb with a marker on the current one
        phase_list: List[Dict[str, Any]] = []
        idx = PHASES.index(phase) if phase in PHASES else 0
        for i, name in enumerate(PHASES):
            phase_list.append(
                {
                    "key": name,
                    "label": name.replace("_", " ").title(),
                    "state": (
                        "done" if i < idx else "current" if i == idx else "upcoming"
                    ),
                }
            )

        headline = project.name or f"Project {project.id}"
        if progress:
            human = f"Day {progress['day']} of {progress['total']}"
            if delayed:
                human += " (deadline shifted)"
        else:
            human = phase.replace("_", " ")

        return {
            "success": True,
            "project_id": project.id,
            "project_name": headline,
            "current_phase": phase,
            "phases": phase_list,
            "day_x_of_y": progress,
            "headline": human,
            "dates": {
                "start": start.isoformat() if start else None,
                "original_end": original_end.isoformat() if original_end else None,
                "revised_end": revised_end.isoformat() if revised_end else None,
                "is_delayed": delayed,
            },
        }

    async def _arun(self, project_id: int) -> Dict[str, Any]:
        return await sync_to_async(self._run)(project_id=project_id)
