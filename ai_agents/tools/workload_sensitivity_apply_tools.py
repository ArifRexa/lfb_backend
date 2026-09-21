"""Throttle A14 — apply a workload sensitivity recommendation (one-click)."""

from __future__ import annotations

from datetime import date
from typing import Any, Dict, Optional, Type

from asgiref.sync import sync_to_async
from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field

from ai_agents.services.workload_sensitivity_tool import (
    get_swimlane_staff_users,
    run_workload_sensitivity_analysis,
)
from project.services.workload_sensitivity_apply import apply_sensitivity_recommendation


class ApplyWorkloadSensitivityInput(BaseModel):
    acting_user_id: int = Field(description="User performing the apply (for audit)")
    move_type: str = Field(description="reassign, reschedule, or split")
    task_id: int = Field(description="Task to act on")
    to_user_id: Optional[int] = Field(default=None, description="Required for reassign")
    shift_days: Optional[int] = Field(default=7, description="For reschedule")
    phase1_hours: Optional[float] = Field(default=None, description="For split")
    phase2_hours: Optional[float] = Field(default=None, description="For split")
    start_date: Optional[str] = Field(default=None, description="Period start YYYY-MM-DD")
    end_date: Optional[str] = Field(default=None, description="Period end YYYY-MM-DD")


class ApplyWorkloadSensitivityRecommendationTool(BaseTool):
    """Apply one sensitivity recommendation via workload HTTP-equivalent services."""

    name: str = "apply_workload_sensitivity_recommendation"
    description: str = """
    Apply a single workload sensitivity recommendation after analyze_workload_sensitivity.
    reassign → updates Task assignee; reschedule → shifts dates; split → parent/child hours.
    """
    args_schema: Type[BaseModel] = ApplyWorkloadSensitivityInput

    def _run(self, **kwargs) -> Dict[str, Any]:
        return self._apply_sync(**kwargs)

    async def _arun(self, **kwargs) -> Dict[str, Any]:
        return await sync_to_async(self._apply_sync)(**kwargs)

    def _apply_sync(self, **kwargs) -> Dict[str, Any]:
        from ai_agents.services.workload_sensitivity_tool import _current_iso_week

        start = kwargs.get("start_date")
        end = kwargs.get("end_date")
        if start and end:
            period_start = date.fromisoformat(start)
            period_end = date.fromisoformat(end)
        else:
            period_start, period_end = _current_iso_week()

        rec = {
            "move_type": kwargs["move_type"],
            "task_id": kwargs["task_id"],
        }
        if kwargs.get("to_user_id") is not None:
            rec["to_user_id"] = kwargs["to_user_id"]
        if kwargs.get("shift_days") is not None:
            rec["shift_days"] = kwargs["shift_days"]
        if kwargs.get("phase1_hours") is not None:
            rec["phase1_hours"] = kwargs["phase1_hours"]
        if kwargs.get("phase2_hours") is not None:
            rec["phase2_hours"] = kwargs["phase2_hours"]

        from user.models import User

        user = User.objects.filter(pk=kwargs["acting_user_id"], is_active=True).first()
        if user is None:
            return {"success": False, "error": "acting_user_id not found"}
        return apply_sensitivity_recommendation(
            rec,
            period_start=period_start,
            period_end=period_end,
            acting_user=user,
        )
