"""
Client Onboarding Tools (WF16).

Two tools:

- `GetOnboardingStatusTool`  — read-only; returns pending + done steps.
- `CompleteOnboardingStepTool` — HITL write; marks a step done and resolves
  the matching badge on completion.

Both are staff-facing. CLIENT users are blocked at the tool layer.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, Optional, Type

from asgiref.sync import sync_to_async
from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field

from ai_agents.tools._scope import client_must
from client.models import ClientProfile, OnboardingChecklist

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Read — anyone on staff
# ---------------------------------------------------------------------------
class GetOnboardingStatusInput(BaseModel):
    client_id: int = Field(description="ClientProfile.id (NOT User.id)")


class GetOnboardingStatusTool(BaseTool):
    name: str = "get_onboarding_status"
    description: str = (
        "Return onboarding checklist for a client: which steps are done, which "
        "are pending, and who owns each pending step. Use `client_id` = "
        "ClientProfile primary key."
    )
    args_schema: Type[BaseModel] = GetOnboardingStatusInput

    def _run(self, client_id: int) -> Dict[str, Any]:
        denied = client_must()
        if denied:
            return {"error": denied, "success": False}

        profile = ClientProfile.objects.filter(id=client_id).select_related("user").first()
        if not profile:
            return {"error": f"Client {client_id} not found", "success": False}

        checklist = OnboardingChecklist.objects.filter(client=profile).first()
        if not checklist:
            return {
                "success": True,
                "client_id": client_id,
                "client_name": profile.company_name or profile.user.name,
                "is_complete": False,
                "steps": [],
                "note": "No onboarding checklist exists yet for this client.",
            }

        steps = checklist.steps or []
        pending = [s for s in steps if s.get("status") != "done"]
        done = [s for s in steps if s.get("status") == "done"]
        return {
            "success": True,
            "client_id": client_id,
            "client_name": profile.company_name or profile.user.name,
            "is_complete": checklist.is_complete,
            "pending_count": len(pending),
            "done_count": len(done),
            "pending_steps": pending,
            "done_steps": done,
        }

    async def _arun(self, client_id: int) -> Dict[str, Any]:
        return await sync_to_async(self._run)(client_id)


# ---------------------------------------------------------------------------
# Write — HITL, staff only
# ---------------------------------------------------------------------------
class CompleteOnboardingStepInput(BaseModel):
    client_id: int = Field(description="ClientProfile.id")
    step_key: str = Field(
        description=(
            "Step key to mark done. One of: billing_address, brand_kit, "
            "portal_activated, preferred_vendor, first_order."
        )
    )


class CompleteOnboardingStepTool(BaseTool):
    name: str = "complete_onboarding_step"
    description: str = (
        "Mark an onboarding step as done for a client. Triggers re-evaluation "
        "of the ONBOARDING_INCOMPLETE badge. Staff only — HITL approved."
    )
    args_schema: Type[BaseModel] = CompleteOnboardingStepInput

    def _run(self, client_id: int, step_key: str) -> Dict[str, Any]:
        denied = client_must()
        if denied:
            return {"error": denied, "success": False}

        profile = ClientProfile.objects.filter(id=client_id).first()
        if not profile:
            return {"error": f"Client {client_id} not found", "success": False}

        checklist = OnboardingChecklist.objects.filter(client=profile).first()
        if not checklist:
            return {
                "error": f"No onboarding checklist exists for client {client_id}",
                "success": False,
            }

        valid_keys = [s.get("key") for s in checklist.steps or []]
        if step_key not in valid_keys:
            return {
                "error": f"Unknown step '{step_key}'. Valid: {valid_keys}",
                "success": False,
            }

        changed = checklist.mark_step_done(step_key)
        if not changed:
            return {
                "success": True,
                "client_id": client_id,
                "step_key": step_key,
                "note": "Step already done, no change.",
            }

        checklist.save(update_fields=["steps", "is_complete", "completed_at", "updated_at"])
        return {
            "success": True,
            "client_id": client_id,
            "step_key": step_key,
            "is_complete": checklist.is_complete,
            "pending_count": len(checklist.pending_steps()),
        }

    async def _arun(self, client_id: int, step_key: str) -> Dict[str, Any]:
        return await sync_to_async(self._run)(client_id, step_key)
