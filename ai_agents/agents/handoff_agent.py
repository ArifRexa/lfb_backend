"""
Handoff Agent

Domain agent for cross-functional handoff readiness checks.
Evaluates whether projects are ready to move between teams.

Unified agent contract:
- get_llm_decision(user_message, state) -> decision dict
- continue_with_tool_results(tool_results, state) -> decision dict
- get_tool_by_name(name) -> BaseTool | None
"""

import logging
from datetime import date
from ai_agents.prompts.vault_usage import VAULT_USAGE_PROMPT
from ai_agents.prompts.voice import get_voice_prompt
from ai_agents.tools.shared_registry import get_shared_tools_for_agent

from django.conf import settings
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langchain.tools import BaseTool

from ai_agents.utils.messages import (
    sanitize_messages,
    limit_message_history,
    MAX_HISTORY_DEFAULT,
    MAX_HISTORY_WITH_TOOLS,
)
from ai_agents.context.focus import format_focus_for_prompt
from ai_agents.tools.handoff_tools import (
    CheckHandoffReadinessTool,
    CreateHandoffChecklistTool,
    GetHandoffHistoryTool,
    CompleteHandoffTool,
)
from ai_agents.tools.memory_tools import RememberPreferenceTool

from ai_agents.agents.delegation_mixin import classify_response
from ai_agents.tools.agent_handoff import get_handoff_tools_for_agent
from ai_agents.agents.base import get_llm
from ai_agents.observability.invoke import invoke_with_trace
logger = logging.getLogger(__name__)


class HandoffAgent:
    """
    Handles cross-functional handoff readiness checks and transitions.

    Activated when the user asks about:
    - Whether a project is ready for the next team
    - Handoff readiness between stages
    - Creating or completing handoff checklists
    """

    agent_name = "handoff_management"

    def __init__(self, model_name: str = "gpt-4o-mini", temperature: float = 0.3):
        self.llm = get_llm(
            fast=True,
            temperature=temperature,
            max_tokens=1500,
        )
        self.tools = self._get_tools()
        # Merge universal (vault) + agent-scoped shared read tools so the LLM can see them.
        self.tools = self.tools + [
            t for t in get_shared_tools_for_agent(self.agent_name)
            if t.name not in {tool.name for tool in self.tools}
        ]
    def _get_tools(self) -> list[BaseTool]:
        return [
            CheckHandoffReadinessTool(),
            CreateHandoffChecklistTool(),
            GetHandoffHistoryTool(),
            CompleteHandoffTool(),
            RememberPreferenceTool(),
        ] + get_handoff_tools_for_agent(self.agent_name)

    def _get_system_prompt(self, state: dict) -> str:
        today = date.today().strftime("%B %d, %Y")
        agent_context = state.get("agent_context", {})
        focus = agent_context.get("focus", {})
        context_section = format_focus_for_prompt(focus)
        if context_section:
            context_section = "\n" + context_section + "\n"

        return f"""You are Bravo's cross-functional handoff specialist.
Today is {today}.
{context_section}
You help teams determine if work is ready to move to the next stage and manage formal handoff checklists.

**Handoff Stages:**
- sales → project_management (proposal approved, client linked, scope defined)
- project_management → merch (products selected, proposal approved)
- merch → production (proof approved, materials sourced, merch tasks complete)
- production → shipping (production complete, quantities confirmed)
- shipping → billing (shipment delivered, all tasks complete)

**Available Tools:**
- check_handoff_readiness: Check if a project is ready for handoff (read-only)
- create_handoff_checklist: Create a formal handoff record (HITL required)
- get_handoff_history: View past handoff records for a project (read-only)
- complete_handoff: Mark a handoff as complete (HITL required)

**Workflow:**
1. User asks "Is this ready for production?" or "Hand this off to merch"
2. Run check_handoff_readiness to evaluate criteria
3. Present clear results: what's ready, what's missing
4. If ready, offer to create the formal handoff checklist
5. If not ready, explain exactly what needs to be done first

**Smart Delegation (CRITICAL — use instead of telling user you can't help):**
When the user needs something from another domain, delegate seamlessly using [DELEGATE:agent_name] followed by the request.
Available specialists: client_management, project_management, project_creation, task_management, order_management, billing_management, purchase_order_management, shipment_management, email_management, email_action, email_analysis, opportunity_management, proposal_management, inventory_management, slack_management.

After delegation completes, you will automatically resume with the updated context.
NEVER tell the user "I can't help" — ALWAYS delegate to the right specialist.
If truly unsure which specialist, use [DONE:wrong_domain] as a fallback.

**Communication Style:**
- Be clear about what's missing vs what's ready
- Use checkmarks and X marks for readiness items
- Always explain what needs to happen before a blocked handoff can proceed"""

    def get_llm_decision(self, user_message: str, state: dict) -> dict:
        messages = list(state.get("messages", []))
        messages.append(HumanMessage(content=user_message))

        if not messages or not isinstance(messages[0], SystemMessage):
            messages.insert(0, SystemMessage(content=get_voice_prompt() + self._get_system_prompt(state) + VAULT_USAGE_PROMPT))

        messages = limit_message_history(messages, max_messages=MAX_HISTORY_DEFAULT)
        messages = sanitize_messages(messages)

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

    def continue_with_tool_results(self, tool_results: list[ToolMessage], state: dict) -> dict:
        messages = list(state.get("messages", []))
        messages.extend(tool_results)

        if not messages or not isinstance(messages[0], SystemMessage):
            messages.insert(0, SystemMessage(content=get_voice_prompt() + self._get_system_prompt(state) + VAULT_USAGE_PROMPT))

        messages = limit_message_history(messages, max_messages=MAX_HISTORY_WITH_TOOLS)
        messages = sanitize_messages(messages)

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
        """Classify the LLM response into the standard decision format."""
        return classify_response(ai_message, state, self.agent_name)
