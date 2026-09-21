"""
Opportunity Agent

Domain agent for pre-proposal intake management.
Handles creating, searching, qualifying, and converting opportunities.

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
from ai_agents.tools.opportunity_conversation_tools import (
    CreateOpportunityFromConversationTool,
)
from ai_agents.tools.opportunity_tools import (
    CreateOpportunityTool,
    SearchOpportunitiesTool,
    GetOpportunityDetailsTool,
    QualifyOpportunityTool,
    UpdateOpportunityTool,
    ConvertToProposalTool,
    ConvertToProjectTool,
)
from ai_agents.tools.client_tools import SearchClientsTool, GetClientDetailsTool
from ai_agents.tools.memory_tools import RememberPreferenceTool

from ai_agents.agents.delegation_mixin import classify_response
from ai_agents.agents.flow_completion import CompletionSpec, detect_completion
from ai_agents.tools.agent_handoff import get_handoff_tools_for_agent
from ai_agents.agents.base import get_llm
from ai_agents.observability.invoke import invoke_with_trace
logger = logging.getLogger(__name__)

# Creating an opportunity completes the opportunity flow.
_OPPORTUNITY_COMPLETION = [
    CompletionSpec(
        tool_name="create_opportunity_from_conversation",
        done_reason="opportunity_created",
        data_keys={
            "opportunity_id": "opportunity_id", "opportunity_code": "code",
        },
    ),
    CompletionSpec(
        tool_name="create_opportunity",
        done_reason="opportunity_created",
        data_keys={
            "opportunity_id": "opportunity_id", "opportunity_code": "code",
        },
    ),
]


class OpportunityAgent:
    """
    Handles all opportunity (pre-proposal intake) operations.

    Activated when the user needs to:
    - Create a new opportunity / intake record
    - Search or review existing opportunities
    - Qualify an opportunity for proposal readiness
    - Convert an opportunity to a proposal or project
    - Update opportunity status, scope, or timeline

    Returns done=True with done_reason="wrong_domain" for out-of-scope requests.
    """

    agent_name = "opportunity_management"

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
            CreateOpportunityFromConversationTool(),
            CreateOpportunityTool(),
            SearchOpportunitiesTool(),
            GetOpportunityDetailsTool(),
            QualifyOpportunityTool(),
            UpdateOpportunityTool(),
            ConvertToProposalTool(),
            ConvertToProjectTool(),
            SearchClientsTool(),
            GetClientDetailsTool(),
            RememberPreferenceTool(),
        ] + get_handoff_tools_for_agent(self.agent_name)

    def _get_system_prompt(self, state: dict) -> str:
        today = date.today().strftime("%B %d, %Y")
        agent_context = state.get("agent_context", {})
        focus = agent_context.get("focus", {})
        context_section = format_focus_for_prompt(focus)
        if context_section:
            context_section = "\n" + context_section + "\n"

        return f"""You are Bravo's opportunity management specialist.
Today is {today}.
{context_section}
You handle all pre-proposal intake: creating, searching, qualifying, and converting opportunities.

An "opportunity" is a business lead or client interest that hasn't yet become a formal proposal or project.
It tracks: client, scope summary, type, budget estimate, target date, urgency, and status.

**Status flow:** NEW → QUALIFIED → PROPOSAL_REQUESTED → CONVERTED / LOST / ARCHIVED

**Available Tools:**

Opportunity CRUD:
- create_opportunity: Create a new opportunity for a client (HITL required)
  REQUIRES: client_id — search for client first if you only have a name
- search_opportunities: Search by title, scope, client, or status
- get_opportunity_details: Full details of a specific opportunity by ID or code (OPP-XXX)
- qualify_opportunity: Check if opportunity is ready for proposal (checklist — read-only)
- update_opportunity: Update status, scope, budget, timeline, or notes (HITL required)
- convert_opportunity_to_proposal: Link to an existing proposal + update status (HITL required)
- convert_opportunity_to_project: Link directly to a project (fast-path, HITL required)

Client helpers:
- search_clients: Find a client by name/email to get their client_id
- get_client_details: Full client details

**Workflow for creating an opportunity:**
1. Prefer `create_opportunity_from_conversation` when the user describes a call or pastes notes — ask 2-3 follow-up questions first, then call with client_id + intake_answers.
2. If client not in focus context, use search_clients to find client_id
3. Gather: title, type, scope, budget (optional), target date (optional), urgency, source, vertical
4. Call the appropriate create tool with client_id + all gathered fields
5. After creation, offer to qualify it or convert to proposal

**Qualification check:**
- Run qualify_opportunity before converting — it shows what's still missing
- Share the checklist with the user so they can fill gaps before converting

**Smart Delegation (CRITICAL — use instead of telling user you can't help):**
When the user needs something from another domain, delegate seamlessly:
- "client info" → [DELEGATE:client_management] <user's request>
- "proposal details" → [DELEGATE:proposal_management] <user's request>
- "project details" → [DELEGATE:project_management] <user's request>
- "create a task" → [DELEGATE:task_management] <user's request>

After delegation completes, you will automatically resume with the updated context.
NEVER tell the user "I can't help" — ALWAYS delegate to the right specialist.
If truly unsure which specialist, use [DONE:wrong_domain] as a fallback.

**Communication Style:**
- Be structured — use bullet points for opportunity details
- Always show the OPP-XXX code after creation
- Confirm status changes before executing
- After qualifying, summarize what's ready and what's missing"""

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
        decision = self._classify_response(ai_message, updated_state)
        # Mark done once an opportunity is created so the brain can hand back.
        return detect_completion(tool_results, _OPPORTUNITY_COMPLETION, decision)

    def get_tool_by_name(self, name: str) -> BaseTool | None:
        for tool in self.tools:
            if tool.name == name:
                return tool
        return None


    def _classify_response(self, ai_message: AIMessage, state: dict) -> dict:
        """Classify the LLM response into the standard decision format."""
        return classify_response(ai_message, state, self.agent_name)
