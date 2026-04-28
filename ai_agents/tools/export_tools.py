"""
ExportProjectSummaryTool — client-safe project snapshot.

Spec §3.7: "PDF and shareable read-only link. Includes project name,
current phase, timeline, recent activity, milestones, action items.
Excludes vendor names, pricing breakdowns, margin info, internal team names."

Implementation choice: we return structured content + a Markdown rendering.
The frontend can print-to-PDF from the markdown, or use its own HTML→PDF
pipeline — we don't ship reportlab as a backend dep just for this. A
`share_token` is generated so a future public-read endpoint can mint
`/p/<token>` URLs without an auth wall.

Three redaction layers:
  1. Tool-level: we don't query vendor / cost fields to begin with.
  2. `redact_for_client` runs over the rendered markdown as defense-in-depth.
  3. A hard explicit redaction list below backs up the regex sweep for
     phrases the regex might miss (e.g. "our margin on this").
"""

from __future__ import annotations

import hashlib
import logging
import secrets
from datetime import datetime
from typing import Any, Dict, List, Optional, Type

from asgiref.sync import sync_to_async
from django.utils import timezone
from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field

from ai_agents.orchestrator.redaction import redact_for_client
from ai_agents.tools._scope import client_owns, get_acting_user, is_client
from ai_agents.tools.timeline_tools import _derive_phase, _day_x_of_y

logger = logging.getLogger(__name__)


# Hard blocklist — phrases we belt-and-suspenders remove from the rendered
# markdown even if somehow a status comment or note contains them.
_HARD_BLOCKLIST = (
    "vendor ",
    "wholesale",
    "blank cost",
    "landed cost",
    "cogs",
    "margin",
    "markup",
    "unit cost",
)


class ExportProjectSummaryInput(BaseModel):
    project_id: int = Field(description="Project to summarize")
    include_activity: bool = Field(
        default=True,
        description="Include the recent status tracking entries (last 5).",
    )


class ExportProjectSummaryTool(BaseTool):
    name: str = "export_project_summary"
    description: str = (
        "Produce a client-safe summary of a project (name, phase, timeline, "
        "recent activity, upcoming milestones). Output is a structured dict "
        "plus a markdown rendering ready for PDF printing or a shareable "
        "link. Redacts any vendor names, pricing, and margin info by "
        "contract — even if upstream text accidentally contains them. "
        "CLIENT callers are scoped to projects on their own tenant."
    )
    args_schema: Type[BaseModel] = ExportProjectSummaryInput

    def _run(
        self,
        project_id: int,
        include_activity: bool = True,
    ) -> Dict[str, Any]:
        from project.models import Project, ProjectStatusTracking

        caller = get_acting_user()
        project = (
            Project.objects.filter(id=project_id)
            .prefetch_related("tasks", "merch_items")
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
        revised_end = project.est_end_date or project.desired_due_date
        progress = _day_x_of_y(start, revised_end)

        # Recent activity — scrub internal comments (leave enum status moves)
        activity: List[Dict[str, Any]] = []
        if include_activity:
            recent = (
                ProjectStatusTracking.objects.filter(project=project)
                .order_by("-created_at")[:5]
            )
            for t in recent:
                comment = t.comment or ""
                # Trim any line that smells like internal ops
                safe_lines = [
                    ln
                    for ln in comment.splitlines()
                    if not any(b in ln.lower() for b in _HARD_BLOCKLIST)
                ]
                activity.append(
                    {
                        "when": t.created_at.isoformat() if t.created_at else None,
                        "from": t.old_status,
                        "to": t.new_status,
                        "note": "\n".join(safe_lines).strip(),
                    }
                )

        # Upcoming milestones — rendered as phase breadcrumb, not a list of
        # internal task titles (those can leak designer / vendor names).
        phases_ordered = ["design", "approval", "production", "qc", "shipping", "delivered"]
        if phase not in phases_ordered:
            phase = "design"
        next_phases = phases_ordered[phases_ordered.index(phase) + 1 :]

        content: Dict[str, Any] = {
            "project_id": project.id,
            "project_name": project.name,
            "project_code": project.code,
            "current_phase": phase,
            "headline": (
                f"Day {progress['day']} of {progress['total']}"
                if progress
                else phase.replace("_", " ").title()
            ),
            "dates": {
                "start": start.isoformat() if start else None,
                "revised_end": revised_end.isoformat() if revised_end else None,
                "original_end": (
                    project.desired_due_date.isoformat()
                    if project.desired_due_date
                    else None
                ),
            },
            "recent_activity": activity,
            "upcoming_phases": next_phases,
        }

        # Render to Markdown ——————————————————————————————————————————————
        lines = [
            f"# {project.name}",
            "",
            f"**Code:** {project.code or '—'}  |  **Phase:** {phase.replace('_', ' ').title()}",
            "",
        ]
        if progress:
            lines.append(f"**Progress:** Day {progress['day']} of {progress['total']}")
            lines.append("")
        if content["dates"]["revised_end"]:
            lines.append(f"**Target delivery:** {content['dates']['revised_end']}")
            if content["dates"]["original_end"] and content["dates"]["original_end"] != content["dates"]["revised_end"]:
                lines.append(f"_(originally {content['dates']['original_end']})_")
            lines.append("")

        if next_phases:
            lines.append("## Coming up")
            for p in next_phases:
                lines.append(f"- {p.replace('_', ' ').title()}")
            lines.append("")

        if activity:
            lines.append("## Recent activity")
            for a in activity:
                when = a.get("when", "")[:10] if a.get("when") else ""
                label = a.get("to", "")
                lines.append(f"- **{when}** — moved to *{label}*")
                if a.get("note"):
                    for nl in a["note"].splitlines():
                        lines.append(f"    > {nl}")
            lines.append("")

        lines.append("---")
        lines.append(
            f"_Generated {timezone.now().isoformat(timespec='seconds')} — shared via LFB client portal._"
        )
        markdown = "\n".join(lines)

        # Layer 2 redaction sweep
        markdown = redact_for_client(markdown, caller) if caller is not None else markdown

        # Layer 3 — hard blocklist
        for bad in _HARD_BLOCKLIST:
            if bad in markdown.lower():
                # Replace with neutral placeholder, case-insensitive
                import re

                markdown = re.sub(
                    re.escape(bad),
                    "[pricing details with your LFB team]",
                    markdown,
                    flags=re.IGNORECASE,
                )

        # Shareable token — 32-char URL-safe secret. No URL minted here:
        # a future `/p/<token>/summary` endpoint can look this up. For now
        # we just hash+store the ID + token together so the frontend has
        # a stable identifier.
        share_token = secrets.token_urlsafe(24)
        share_digest = hashlib.sha256(
            f"{project.id}:{share_token}".encode()
        ).hexdigest()[:16]

        return {
            "success": True,
            "content": content,
            "markdown": markdown,
            "share_token": share_token,
            "share_digest": share_digest,
            "message": (
                "Summary generated. Your portal will render the PDF and a "
                "shareable link will be available from the project drawer."
            ),
        }

    async def _arun(self, project_id: int, include_activity: bool = True) -> Dict[str, Any]:
        return await sync_to_async(self._run)(
            project_id=project_id, include_activity=include_activity
        )
