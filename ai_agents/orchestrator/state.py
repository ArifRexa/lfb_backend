"""
Pydantic AgentState — typed wrapper around the session metadata dict.

This WRAPS the existing session metadata; it does not replace the DB schema.
BusinessSession.metadata JSONField stores everything — we add new keys alongside existing ones.
"""

from __future__ import annotations

from pydantic import BaseModel, Field


class FocusContext(BaseModel):
    """Currently focused entities (client, project, task, order)."""

    client: dict | None = None
    project: dict | None = None
    task: dict | None = None
    order: dict | None = None

    def has_any(self) -> bool:
        return any([self.client, self.project, self.task, self.order])


class DelegationFrame(BaseModel):
    """A single frame in the delegation stack (for future multi-agent delegation)."""

    agent_name: str
    task_description: str = ""
    parent_agent: str = "supervisor"


class AgentState(BaseModel):
    """
    Typed state for the orchestrator.

    Wraps the session metadata dict with typed access. Can be constructed
    from an existing state dict and serialized back.
    """

    current_agent: str = "supervisor"
    messages: list = Field(default_factory=list)

    # Agent context (focus, last agent, done reason, etc.)
    agent_context: dict = Field(default_factory=dict)
    focus: FocusContext = Field(default_factory=FocusContext)

    # User preferences from UserContext
    user_context: list = Field(default_factory=list)

    # Delegation stack for multi-agent handoffs (Phase 2+)
    delegation_stack: list[DelegationFrame] = Field(default_factory=list)

    # Token/cost tracking for current session
    total_llm_calls: int = 0
    total_input_tokens: int = 0
    total_output_tokens: int = 0

    model_config = {"arbitrary_types_allowed": True}

    @classmethod
    def from_state_dict(cls, state: dict) -> AgentState:
        """
        Construct AgentState from the existing state dict returned by
        session_manager.load_state().
        """
        agent_context = state.get("agent_context", {})
        focus_data = agent_context.get("focus", {})

        return cls(
            current_agent=state.get("current_agent", "supervisor"),
            messages=state.get("messages", []),
            agent_context=agent_context,
            focus=FocusContext(**{
                k: v for k, v in focus_data.items()
                if k in FocusContext.model_fields
            }),
            user_context=state.get("user_context", []),
            delegation_stack=[
                DelegationFrame(**f) for f in agent_context.get("delegation_stack", [])
            ],
            total_llm_calls=agent_context.get("total_llm_calls", 0),
            total_input_tokens=agent_context.get("total_input_tokens", 0),
            total_output_tokens=agent_context.get("total_output_tokens", 0),
        )

    def to_state_dict(self) -> dict:
        """Convert back to the dict format expected by agents and session manager."""
        return {
            "current_agent": self.current_agent,
            "messages": self.messages,
            "agent_context": self.agent_context,
            "user_context": self.user_context,
        }
