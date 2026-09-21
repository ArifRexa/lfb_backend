"""Throttle A14 — AnalyzeWorkloadSensitivityTool (B20 wrapper)."""

from __future__ import annotations

from datetime import date
from typing import Any, Dict, List, Optional, Type

from asgiref.sync import sync_to_async
from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field

from ai_agents.services.workload_sensitivity_tool import run_workload_sensitivity_analysis
from user.constants import UserRoleChoices


class AnalyzeWorkloadSensitivityInput(BaseModel):
    target_utilization_pct: float = Field(
        description="Target team utilization percentage (e.g. 90 to keep everyone under 90%)."
    )
    include_pipeline: bool = Field(
        default=False,
        description="Include pipeline opportunity hours in over-target calculation (B20 flag).",
    )
    start_date: Optional[str] = Field(
        default=None,
        description="Period start YYYY-MM-DD. Omit with end_date to use current ISO week.",
    )
    end_date: Optional[str] = Field(
        default=None,
        description="Period end YYYY-MM-DD.",
    )
    role: Optional[str] = Field(
        default=None,
        description="Optional filter to a single UserRoleChoices value.",
    )
    user_ids: Optional[List[int]] = Field(
        default=None,
        description="Optional list of user IDs to include in the analysis.",
    )


class AnalyzeWorkloadSensitivityTool(BaseTool):
    """
    Read-only workload sensitivity analysis for capacity rebalancing.

    Uses the shared B20 service (reassign move recommendations only). This tool
    does not apply moves; reassign apply is POST /api/v1/project/workload/reassign/
    (B19, active and tentative tasks). limitations[] lists remaining gaps (e.g.
    reschedule/split).
    """

    name: str = "analyze_workload_sensitivity"
    description: str = """
    Analyze team workload against a target utilization threshold.
    Returns who is over target and ranked reassign-only move recommendations
    with before/after utilization impact. Call this when the user asks how to
    keep everyone under X%, optimize the swimlane, or reduce overload.
    To apply a reassign recommendation, direct the user to the workload reassign
    API (B19); this tool only analyzes. Check limitations in the response.
    """
    args_schema: Type[BaseModel] = AnalyzeWorkloadSensitivityInput

    def _run(self, **kwargs) -> Dict[str, Any]:
        return self._analyze_sync(**kwargs)

    async def _arun(self, **kwargs) -> Dict[str, Any]:
        return await sync_to_async(self._analyze_sync)(**kwargs)

    def _analyze_sync(self, **kwargs) -> Dict[str, Any]:
        start = kwargs.get("start_date")
        end = kwargs.get("end_date")
        start_date = date.fromisoformat(start) if start else None
        end_date = date.fromisoformat(end) if end else None
        return run_workload_sensitivity_analysis(
            target_utilization_pct=float(kwargs["target_utilization_pct"]),
            include_pipeline=bool(kwargs.get("include_pipeline", False)),
            start_date=start_date,
            end_date=end_date,
            role=kwargs.get("role"),
            user_ids=kwargs.get("user_ids"),
        )
