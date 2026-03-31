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

from django.conf import settings
from langchain_openai import ChatOpenAI
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langchain.tools import BaseTool

from ai_agents.utils.messages import sanitize_messages, limit_message_history
from ai_agents.context.focus import format_focus_for_prompt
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

logger = logging.getLogger(__name__)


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
        self.llm = ChatOpenAI(
            model=model_name,
            temperature=temperature,
            max_tokens=1500,
            api_key=settings.OPENAI_API_KEY,
        )
        self.tools = self._get_tools()

    def _get_tools(self) -> list[BaseTool]:
        return [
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
        ]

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
1. If client not in focus context, use search_clients to find client_id
2. Gather: title, type, scope, budget (optional), target date (optional), urgency, source
3. Call create_opportunity with client_id + all gathered fields
4. After creation, offer to qualify it or convert to proposal

**Qualification check:**
- Run qualify_opportunity before converting — it shows what's still missing
- Share the checklist with the user so they can fill gaps before converting

**When to signal wrong domain:**
- "create a proposal" → use [DONE:wrong_domain] (that's ProposalAgent)
- "create a project" → use [DONE:wrong_domain] (that's ProjectCreationAgent)
- "create a task" → use [DONE:wrong_domain]
- "show me orders" → use [DONE:wrong_domain]
NEVER say "I can't help" without including [DONE:wrong_domain].

**Communication Style:**
- Be structured — use bullet points for opportunity details
- Always show the OPP-XXX code after creation
- Confirm status changes before executing
- After qualifying, summarize what's ready and what's missing"""

    def get_llm_decision(self, user_message: str, state: dict) -> dict:
        messages = list(state.get("messages", []))
        messages.append(HumanMessage(content=user_message))

        if not messages or not isinstance(messages[0], SystemMessage):
            messages.insert(0, SystemMessage(content=self._get_system_prompt(state)))

        messages = limit_message_history(messages, max_messages=20)
        messages = sanitize_messages(messages)

        llm_with_tools = self.llm.bind_tools(self.tools)
        ai_message = llm_with_tools.invoke(messages)

        messages.append(ai_message)
        updated_state = {**state, "messages": messages}
        return self._classify_response(ai_message, updated_state)

    def continue_with_tool_results(self, tool_results: list[ToolMessage], state: dict) -> dict:
        messages = list(state.get("messages", []))
        messages.extend(tool_results)

        if not messages or not isinstance(messages[0], SystemMessage):
            messages.insert(0, SystemMessage(content=self._get_system_prompt(state)))

        messages = limit_message_history(messages, max_messages=30)
        messages = sanitize_messages(messages)

        llm_with_tools = self.llm.bind_tools(self.tools)
        ai_message = llm_with_tools.invoke(messages)

        messages.append(ai_message)
        updated_state = {**state, "messages": messages}
        return self._classify_response(ai_message, updated_state)

    def get_tool_by_name(self, name: str) -> BaseTool | None:
        for tool in self.tools:
            if tool.name == name:
                return tool
        return None

    _WRONG_DOMAIN_PHRASES = [
        "unable to assist",
        "can't help with",
        "cannot help with",
        "not my area",
        "outside my scope",
        "beyond my capabilities",
        "i'm not able to",
        "i am not able to",
        "not within my domain",
    ]

    def _classify_response(self, ai_message: AIMessage, state: dict) -> dict:
        content = ai_message.content if hasattr(ai_message, "content") else ""
        tool_calls = ai_message.tool_calls if hasattr(ai_message, "tool_calls") else []

        done = False
        done_reason = None
        if "[DONE:" in content:
            done = True
            start = content.find("[DONE:") + 6
            end = content.find("]", start)
            if end > start:
                done_reason = content[start:end].strip()
            content = content.replace(f"[DONE:{done_reason}]", "").strip()
            ai_message = AIMessage(content=content)

        if not done and not tool_calls and content:
            content_lower = content.lower()
            if any(phrase in content_lower for phrase in self._WRONG_DOMAIN_PHRASES):
                done = True
                done_reason = "wrong_domain"

        if done:
            response_type = "done"
        elif tool_calls:
            response_type = "tool_calls"
        else:
            response_type = "text"

        return {
            "response_type": response_type,
            "ai_message": ai_message,
            "tool_calls": tool_calls or [],
            "route_to": None,
            "state": state,
            "done": done,
            "done_reason": done_reason,
            "done_data": {},
        }
