"""
SubmitDesignFeedbackTool — structured feedback at design approval gates.

Spec §5 Scenario 3: replace free-text "looks fine" with a small fixed set
of enums so the designer gets actionable direction:

  - logo_placement:  good | move_up | move_down | bigger | smaller
  - colors:          good | too_dark | too_bright | wrong_colors
  - layout:          works | too_crowded | too_empty | wrong_vibe
  - note:            optional free text for anything outside the enums

On submit we:

  1. Bump the project to `REVISION` status with a comment summarizing the
     three enum answers (recorded in `ProjectStatusTracking`).
  2. Create a subtask under the project's design work, assigned to a
     design lead, whose title summarizes the revision and description
     contains the structured breakdown.

Caller must be a CLIENT user with the `approve_designs` capability on
this tenant. Enforced via `require_capability`.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, Literal, Optional, Type

from asgiref.sync import sync_to_async
from django.db import transaction
from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field

from ai_agents.tools._scope import client_owns, get_acting_user, is_client, require_capability

logger = logging.getLogger(__name__)


LOGO_PLACEMENT = Literal["good", "move_up", "move_down", "bigger", "smaller"]
COLORS = Literal["good", "too_dark", "too_bright", "wrong_colors"]
LAYOUT = Literal["works", "too_crowded", "too_empty", "wrong_vibe"]


# Human-readable phrasing for the designer-facing task description.
_LOGO_PHRASE = {
    "good": "Logo placement approved.",
    "move_up": "Move logo up.",
    "move_down": "Move logo down.",
    "bigger": "Make logo bigger.",
    "smaller": "Make logo smaller.",
}
_COLORS_PHRASE = {
    "good": "Colors approved.",
    "too_dark": "Colors are too dark — lighten.",
    "too_bright": "Colors are too bright — tone down.",
    "wrong_colors": "Wrong colors — needs brand-matched palette.",
}
_LAYOUT_PHRASE = {
    "works": "Layout approved.",
    "too_crowded": "Layout too crowded — simplify.",
    "too_empty": "Layout too empty — add density.",
    "wrong_vibe": "Layout vibe off — rethink composition.",
}


class SubmitDesignFeedbackInput(BaseModel):
    project_id: int = Field(description="Project receiving the feedback")
    logo_placement: LOGO_PLACEMENT = Field(description="Logo placement verdict")
    colors: COLORS = Field(description="Color verdict")
    layout: LAYOUT = Field(description="Layout verdict")
    note: str = Field(
        default="",
        description="Optional free-text note for anything outside the enums (max 500 chars)",
    )


class SubmitDesignFeedbackTool(BaseTool):
    name: str = "submit_design_feedback"
    description: str = (
        "Record structured design feedback for a project — three enum fields "
        "(logo_placement, colors, layout) plus an optional free-text note. "
        "Creates a ProjectStatusTracking entry moving the project to REVISION "
        "and a design subtask summarizing the requested changes. CLIENT callers "
        "need the `approve_designs` capability."
    )
    args_schema: Type[BaseModel] = SubmitDesignFeedbackInput

    def _run(
        self,
        project_id: int,
        logo_placement: str,
        colors: str,
        layout: str,
        note: str = "",
    ) -> Dict[str, Any]:
        caller = get_acting_user()

        denied = require_capability("approve_designs")
        if denied:
            return {
                "error": denied["error"],
                "redirect": denied.get("redirect"),
                "success": False,
            }

        from project.constants import ProjectStatusChoices, TaskStatusChoices
        from project.models import Project, ProjectStatusTracking
        from project.models.task import Task
        from user.constants import UserRoleChoices
        from user.models import User

        project = Project.objects.filter(id=project_id).first()
        if project is None:
            return {"error": f"Project {project_id} not found.", "success": False}

        if is_client(caller):
            denied = client_owns(project, client_path="client")
            if denied:
                return {"error": denied, "success": False}

        # Cap note length defensively — LLMs sometimes pad these out
        note = (note or "").strip()
        if len(note) > 500:
            note = note[:497] + "..."

        summary_lines = [
            f"- Logo: {logo_placement}",
            f"- Colors: {colors}",
            f"- Layout: {layout}",
        ]
        if note:
            summary_lines.append(f"- Note: {note}")
        summary = "\n".join(summary_lines)

        designer_lines = [
            _LOGO_PHRASE.get(logo_placement, f"Logo: {logo_placement}"),
            _COLORS_PHRASE.get(colors, f"Colors: {colors}"),
            _LAYOUT_PHRASE.get(layout, f"Layout: {layout}"),
        ]
        if note:
            designer_lines.append(f"Client note: {note}")

        # Pick a design lead as the assignee. Fall back to unassigned — Jana
        # / Michael will triage internally if no lead is active.
        designer = (
            User.objects.filter(
                role=UserRoleChoices.DESIGN_LEAD, is_active=True
            ).first()
        )

        try:
            with transaction.atomic():
                old_status = project.status
                if old_status != ProjectStatusChoices.REVISION:
                    project.status = ProjectStatusChoices.REVISION
                    project.save(update_fields=["status", "revision_at", "updated_at"])

                tracking = ProjectStatusTracking.objects.create(
                    project=project,
                    old_status=old_status,
                    new_status=ProjectStatusChoices.REVISION,
                    comment=f"Client design feedback\n{summary}",
                )

                task_name = "Design revision — client feedback"
                task = Task.objects.create(
                    project=project,
                    name=task_name,
                    description="\n".join(designer_lines),
                    status=TaskStatusChoices.PENDING,
                    assignee=designer,
                )
        except Exception as exc:
            logger.error("submit_design_feedback: write failed: %s", exc)
            return {
                "error": f"Couldn't record feedback: {exc}",
                "success": False,
            }

        logger.info(
            "[design_feedback] project=%s by=%s logo=%s colors=%s layout=%s note=%s",
            project.id,
            getattr(caller, "id", "?"),
            logo_placement,
            colors,
            layout,
            bool(note),
        )

        return {
            "success": True,
            "project_id": project.id,
            "status_tracking_id": tracking.id,
            "task_id": task.id,
            "assignee": getattr(designer, "name", None),
            "summary": summary,
            "message": "Sent to the design team. You'll see the revised mockup in 2-3 days.",
        }

    async def _arun(
        self,
        project_id: int,
        logo_placement: str,
        colors: str,
        layout: str,
        note: str = "",
    ) -> Dict[str, Any]:
        return await sync_to_async(self._run)(
            project_id=project_id,
            logo_placement=logo_placement,
            colors=colors,
            layout=layout,
            note=note,
        )
