"""Pydantic schemas for the Bravo Brain.

Extends the existing planner schemas (``ai_agents/schemas/plan.py``) with the
pieces the brain adds on top of the read-only skeleton:

- ``IntentFrame``  — perception output (what kind of command is this?)
- ``ToolCard``     — one row in the runtime capability catalog
- ``BrainStep`` / ``BrainPlan`` — a TYPED, tool-level execution plan
- ``StepResult``   — captured result of a single executed step
"""

from typing import List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

from ai_agents.schemas.plan import ExtractedEntities

# Step kinds the brain understands.
#   gather     — read-only lookup, auto-approved, feeds context to later steps
#   conditional— read + evaluate a true/false condition; if FALSE, dependent
#                steps are pruned and the brain stops with the reason
#   execute    — a write/mutation, always passes through existing HITL
#   delegate   — hand the whole sub-goal to a dedicated wizard/workflow agent;
#                that agent runs its own multi-turn flow, then the brain resumes
#   clarify    — pause and ask the user ONE focused question
#   synthesize — compose the final answer (handled by the executor, not an agent)
StepKind = Literal["gather", "conditional", "execute", "delegate", "clarify", "synthesize"]

# What kind of command did the user give?
#   direct    — one obvious tool/agent; fast-lane straight to existing routing
#   delegate  — maps to a dedicated guided flow (wizard/workflow); hand it off
#               whole instead of micro-executing tools
#   query     — read-only, possibly multi-step information request
#   task      — requires one or more writes / actions
#   ambiguous — under-specified; brain should clarify before planning
IntentMode = Literal["direct", "delegate", "query", "task", "ambiguous"]


class IntentFrame(BaseModel):
    """Perception output — the brain's read on a single user command."""

    model_config = ConfigDict(extra="forbid")

    mode: IntentMode = Field(
        description=(
            "direct = one obvious tool can satisfy it (fast-lane); "
            "query = read-only info request; "
            "task = needs one or more writes/actions; "
            "ambiguous = under-specified, clarify first"
        )
    )
    summary: str = Field(
        description="One sentence restating what the user actually wants done."
    )
    candidate_domains: List[str] = Field(
        default_factory=list,
        description="Agent names from the registry the command likely touches.",
    )
    direct_agent: Optional[str] = Field(
        default=None,
        description="When mode=direct, the single agent to fast-lane to. Else null.",
    )
    delegate_agent: Optional[str] = Field(
        default=None,
        description=(
            "When mode=delegate, the dedicated wizard/workflow agent to hand the "
            "whole flow to (e.g. 'project_creation', 'quote_management'). Else null."
        ),
    )
    delegate_workflow: Optional[str] = Field(
        default=None,
        description=(
            "When mode=delegate, the workflow id to run if one is named (e.g. "
            "'create_quote'). Optional hint; null when the agent is itself a wizard."
        ),
    )
    needs_clarification: bool = Field(
        default=False,
        description="True only when the request cannot be planned without more info.",
    )
    clarifying_question: Optional[str] = Field(
        default=None,
        description="The single question to ask when needs_clarification=True.",
    )
    entities: Optional[ExtractedEntities] = Field(
        default=None,
        description="Named entities found in the message. Null if none. Never invent.",
    )


class ToolCard(BaseModel):
    """One capability the brain can plan around — a single tool, with the
    metadata the planner needs to reason about it."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(description="Tool name, e.g. 'create_quote'.")
    description: str = Field(description="What the tool does.")
    owner_agent: str = Field(description="Agent that owns/exposes this tool.")
    is_write: bool = Field(
        description="True if the tool mutates data (requires HITL approval)."
    )
    required_args: List[str] = Field(
        default_factory=list,
        description="Names of required input fields with no default.",
    )
    allowed_for_clients: bool = Field(
        default=False,
        description="True if the owning agent is client-safe.",
    )

    def to_prompt_line(self) -> str:
        """Compact one-liner for inclusion in a planner prompt."""
        kind = "WRITE" if self.is_write else "READ"
        args = f" args={','.join(self.required_args)}" if self.required_args else ""
        return f"- {self.name} ({self.owner_agent}, {kind}){args}: {self.description}"


class FlowCard(BaseModel):
    """A dedicated, multi-turn guided flow the brain can delegate to whole —
    either a registered workflow (``workflows/registry.py``) or a wizard agent
    that owns its own conversation (e.g. ``project_creation``)."""

    model_config = ConfigDict(extra="forbid")

    agent: str = Field(description="Agent that runs the flow, e.g. 'quote_management'.")
    workflow: Optional[str] = Field(
        default=None,
        description="Workflow id if this is a registered workflow; null for wizard agents.",
    )
    name: str = Field(description="Human label, e.g. 'Create Quote'.")
    triggers: List[str] = Field(
        default_factory=list,
        description="Example phrases that should hand off to this flow.",
    )
    allowed_for_clients: bool = Field(default=False)

    def to_prompt_line(self) -> str:
        wf = f" workflow={self.workflow}" if self.workflow else ""
        trig = "; ".join(self.triggers[:4])
        return f"- {self.name} (agent={self.agent}{wf}): {trig}"


class BrainStep(BaseModel):
    """A single typed step in a BrainPlan."""

    model_config = ConfigDict(extra="forbid")

    n: int = Field(description="Step number, 1-indexed.")
    kind: StepKind = Field(description="gather | execute | delegate | clarify | synthesize")
    agent: str = Field(
        description=(
            "Agent that runs this step. For delegate, the dedicated wizard/workflow "
            "agent. Use 'brain' for synthesize/clarify."
        )
    )
    tool: Optional[str] = Field(
        default=None,
        description="Preferred tool name from the catalog, if known. Optional hint.",
    )
    workflow: Optional[str] = Field(
        default=None,
        description="For kind=delegate: the workflow id to run, if one is named.",
    )
    intent: str = Field(description="One concrete sentence describing this step's goal.")
    question: Optional[str] = Field(
        default=None,
        description="For kind=clarify: the question to ask the user.",
    )
    depends_on: List[int] = Field(
        default_factory=list,
        description="Step numbers that must complete before this one.",
    )


class BrainPlan(BaseModel):
    """A typed, tool-aware execution plan."""

    reasoning: str = Field(description="Why this plan and this ordering.")
    steps: List[BrainStep] = Field(min_length=1)

    @property
    def has_writes(self) -> bool:
        # Only ad-hoc tool writes count here; delegate steps carry their own
        # workflow HITL, so they are NOT counted as brain-level writes.
        return any(s.kind == "execute" for s in self.steps)

    @property
    def write_count(self) -> int:
        return sum(1 for s in self.steps if s.kind == "execute")

    @property
    def has_delegations(self) -> bool:
        return any(s.kind == "delegate" for s in self.steps)

    @property
    def delegate_steps(self) -> List[BrainStep]:
        return [s for s in self.steps if s.kind == "delegate"]

    @property
    def clarify_steps(self) -> List[BrainStep]:
        return [s for s in self.steps if s.kind == "clarify"]


class StepResult(BaseModel):
    """Captured outcome of one executed step (for reflection + synthesis)."""

    model_config = ConfigDict(extra="forbid")

    n: int
    kind: StepKind
    agent: str
    tool: Optional[str] = None
    success: bool = False
    output: str = ""
    summary: str = ""
