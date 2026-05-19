"""Pydantic schemas for the Bravo planner/executor."""

from typing import List, Literal, Optional
from pydantic import BaseModel, ConfigDict, Field


class IntentClassification(BaseModel):
    """Cheap classifier output: is this query simple or multi-domain?"""

    complexity: Literal["simple", "multi_domain"] = Field(
        description="simple = one agent can answer; multi_domain = needs 2+ agents or steps"
    )
    domains: List[str] = Field(
        default_factory=list,
        description="Agent names from registry the query likely touches",
    )
    needs_plan: bool = Field(
        description="True only when complexity=multi_domain and ≥2 distinct steps required"
    )
    reasoning: str = Field(description="One sentence explaining the call")


class PlanStep(BaseModel):
    """A single executable step in an ExecutionPlan."""

    n: int = Field(description="Step number, 1-indexed")
    agent: str = Field(description="Agent name from AGENT_REGISTRY")
    intent: str = Field(description="One-line goal for this step")
    depends_on: List[int] = Field(
        default_factory=list,
        description="Step numbers that must complete before this can run",
    )
    parallel_group: int = Field(
        default=0,
        description="Steps with the same group run concurrently. 0 = run alone.",
    )


class ExecutionPlan(BaseModel):
    """Multi-step plan produced by PlannerAgent and consumed by PlanExecutor."""

    reasoning: str = Field(description="Why this plan, and why the chosen ordering")
    steps: List[PlanStep] = Field(min_length=1)
    estimated_cost_tokens: Optional[int] = Field(
        default=None, description="Rough token-budget estimate"
    )


class ExtractedEntities(BaseModel):
    """Named entities extracted from the user message by the router."""

    model_config = ConfigDict(extra="forbid")

    project_code: Optional[str] = Field(default=None, description="e.g. 'C001', 'P-042'")
    project_name: Optional[str] = Field(default=None, description="Free-text project name if mentioned")
    client_name: Optional[str] = Field(default=None, description="Company or person name")
    order_code: Optional[str] = Field(default=None, description="e.g. 'SO-089'")
    task_code: Optional[str] = Field(default=None, description="e.g. 'T-12'")
    quote_code: Optional[str] = Field(default=None, description="e.g. 'QT-07'")
    filter: Optional[str] = Field(default=None, description="e.g. 'overdue', 'pending', 'approved'")
    action_type: Optional[str] = Field(default=None, description="list/create/update/delete/show/summarise")


class RouterDecision(BaseModel):
    """Unified router output — ONE decision per user turn."""

    model_config = ConfigDict(extra="forbid")

    action: Literal["route", "plan", "answer"] = Field(
        description=(
            "route = hand off to ONE specialist agent; "
            "plan = multi-domain READ query needs planner; "
            "answer = greeting / chit-chat / clarification (router responds directly)"
        )
    )
    target: Optional[str] = Field(
        default=None,
        description="Agent name when action=route. Null when action=answer or plan.",
    )
    answer: Optional[str] = Field(
        default=None,
        description="Direct user-visible text when action=answer. Keep it brief.",
    )
    reasoning: str = Field(
        description="One sentence explaining the choice. Shown in logs, not to user."
    )
    extracted: Optional[ExtractedEntities] = Field(
        default=None,
        description=(
            "Named entities found in the message. Null if nothing useful found. "
            "Never invent values."
        ),
    )
