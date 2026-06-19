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
#   gather    — read-only lookup, auto-approved, feeds context to later steps
#   execute   — a write/mutation, always passes through existing HITL
#   clarify   — pause and ask the user ONE focused question
#   synthesize— compose the final answer (handled by the executor, not an agent)
StepKind = Literal["gather", "execute", "clarify", "synthesize"]

# What kind of command did the user give?
#   direct    — one obvious tool/agent; fast-lane straight to existing routing
#   query     — read-only, possibly multi-step information request
#   task      — requires one or more writes / actions
#   ambiguous — under-specified; brain should clarify before planning
IntentMode = Literal["direct", "query", "task", "ambiguous"]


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


class BrainStep(BaseModel):
    """A single typed step in a BrainPlan."""

    model_config = ConfigDict(extra="forbid")

    n: int = Field(description="Step number, 1-indexed.")
    kind: StepKind = Field(description="gather | execute | clarify | synthesize")
    agent: str = Field(
        description="Agent that runs this step. Use 'brain' for synthesize/clarify."
    )
    tool: Optional[str] = Field(
        default=None,
        description="Preferred tool name from the catalog, if known. Optional hint.",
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
        return any(s.kind == "execute" for s in self.steps)

    @property
    def write_count(self) -> int:
        return sum(1 for s in self.steps if s.kind == "execute")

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
