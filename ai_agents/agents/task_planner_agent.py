"""
Task Planner Agent
==================

Multi-turn conversational agent that drafts a task plan for an existing
project, walks the user through HITL approve/edit per task, and commits
each one to the DB through the standard orchestrator tool loop.

Sits alongside the existing one-shot `task_generator` (button-triggered
batch flow). Both stay registered:
- `task_generator`: fast batch from button — creates ALL tasks at once,
  user reviews after the fact in a separate UI.
- `task_planner` (this agent): conversational, vault-grounded, per-task
  HITL — user shapes the plan before any DB writes.

Conforms to the unified agent contract:
- get_llm_decision(user_message, state) -> decision dict
- continue_with_tool_results(tool_results, state) -> decision dict
- get_tool_by_name(name) -> BaseTool | None
"""

from __future__ import annotations

import logging
from datetime import date

from langchain.tools import BaseTool
from langchain_core.messages import (
    AIMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)

from ai_agents.agents.base import get_llm
from ai_agents.observability.invoke import invoke_with_trace
from ai_agents.agents.delegation_mixin import classify_response
from ai_agents.context.focus import format_focus_for_prompt
from ai_agents.prompts.task_planner_prompt import TASK_PLANNER_PROMPT
from ai_agents.prompts.vault_usage import VAULT_USAGE_PROMPT
from ai_agents.prompts.voice import get_voice_prompt
from ai_agents.tools.shared_registry import get_shared_tools_for_agent
from ai_agents.tools.task_planner_tools import (
    CommitNextDraftTaskTool,
    GetTaskPlanStatusTool,
    PrepareTaskPlanTool,
    SetTaskPlanTasksTool,
    SkipDraftTaskTool,
)
from ai_agents.tools.project_tools import GetProjectDetailsTool
from ai_agents.tools.smart_search_tool import SmartSearchTool

logger = logging.getLogger(__name__)


class TaskPlannerAgent:
    """Conversational task-breakdown agent with per-task HITL."""

    agent_name = "task_planner"

    def __init__(
        self,
        model_name: str = "gpt-4o-mini",
        temperature: float = 0.2,
    ):
        # Slightly higher tokens than the average agent: the LLM produces a
        # full structured task list in one call when set_task_plan_tasks fires.
        self.llm = get_llm(
            fast=False,
            temperature=temperature,
            max_tokens=4000,
        )
        self.tools = self._get_tools()
        # Universal vault tools come in via the shared registry — the prompt
        # leans on vault_read_note specifically, so we MUST have it.
        self.tools = self.tools + [
            t for t in get_shared_tools_for_agent(self.agent_name)
            if t.name not in {tool.name for tool in self.tools}
        ]

    def _get_tools(self) -> list[BaseTool]:
        return [
            # Resolution helpers (find the project by name if focus is missing)
            SmartSearchTool(),
            GetProjectDetailsTool(),
            # Planner-specific tools
            PrepareTaskPlanTool(),
            SetTaskPlanTasksTool(),
            CommitNextDraftTaskTool(),
            SkipDraftTaskTool(),
            GetTaskPlanStatusTool(),
        ]

    # ------------------------------------------------------------------ prompt
    def _get_system_prompt(self, state: dict) -> str:
        today = date.today().strftime("%B %d, %Y")
        agent_context = state.get("agent_context", {}) or {}
        focus = dict(agent_context.get("focus", {}) or {})

        # Backward-compat: tolerate the older flat fields some callers still set.
        if not focus.get("project") and agent_context.get("project_id"):
            focus["project"] = {
                "id": agent_context["project_id"],
                "code": agent_context.get("project_code", ""),
                "name": agent_context.get("project_name", ""),
            }

        context_section = format_focus_for_prompt(focus)
        if context_section:
            context_section = "\n" + context_section + "\n"

        # The planner needs session_id in args of prepare_task_plan; surface
        # it explicitly so the LLM stops asking "what session?".
        session_id = state.get("session_id") or ""
        session_section = f"\n**Current chat session_id:** `{session_id}`\n" if session_id else ""

        return f"""Today is {today}.
{context_section}{session_section}
{TASK_PLANNER_PROMPT}"""

    # --------------------------------------------------------------- LLM calls
    def get_llm_decision(self, user_message: str, state: dict) -> dict:
        messages = list(state.get("messages", []))
        messages.append(HumanMessage(content=user_message))

        if not messages or not isinstance(messages[0], SystemMessage):
            messages.insert(
                0,
                SystemMessage(
                    content=get_voice_prompt() + self._get_system_prompt(state) + VAULT_USAGE_PROMPT
                ),
            )

        # No history-trim helper here on purpose: the planner conversation is
        # short (typically 5-15 turns) and we want the full context every turn
        # so the LLM remembers which draft_id it's working on.

        llm_with_tools = self.llm.bind_tools(self.tools)
        ai_message = invoke_with_trace(

            llm_with_tools,

            messages,

            operation_name="agent_tool_loop",

            agent_name=self.agent_name,

            phase="decision",

        )

        messages.append(ai_message)
        updated_state = {**state, "messages": messages}
        return self._classify_response(ai_message, updated_state)

    def continue_with_tool_results(
        self, tool_results: list[ToolMessage], state: dict
    ) -> dict:
        messages = list(state.get("messages", []))
        messages.extend(tool_results)

        if not messages or not isinstance(messages[0], SystemMessage):
            messages.insert(
                0,
                SystemMessage(
                    content=get_voice_prompt() + self._get_system_prompt(state) + VAULT_USAGE_PROMPT
                ),
            )

        llm_with_tools = self.llm.bind_tools(self.tools)
        ai_message = invoke_with_trace(

            llm_with_tools,

            messages,

            operation_name="agent_tool_loop",

            agent_name=self.agent_name,

            phase="continue",

        )

        messages.append(ai_message)
        updated_state = {**state, "messages": messages}
        return self._classify_response(ai_message, updated_state)

    def get_tool_by_name(self, name: str) -> BaseTool | None:
        for tool in self.tools:
            if tool.name == name:
                return tool
        return None

    def _classify_response(self, ai_message: AIMessage, state: dict) -> dict:
        return classify_response(ai_message, state, self.agent_name)
