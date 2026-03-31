"""
Proposal Agent

Domain agent for proposal management — creating, versioning, reviewing, and converting proposals.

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
from ai_agents.tools.proposal_tools import (
    GetProposalDetailsTool,
    CreateProposalVersionTool,
    CompareVersionsTool,
    DuplicateProposalTool,
    CheckProposalReadinessTool,
    RouteForReviewTool,
    ApproveProposalTool,
    RejectProposalTool,
    GetPricingReferencesTool,
)
from ai_agents.tools.client_tools import SearchClientsTool, GetClientDetailsTool
from ai_agents.tools.project_management_tools import SearchProjectsTool, GetProjectDetailsByIdTool
from ai_agents.tools.memory_tools import RememberPreferenceTool

logger = logging.getLogger(__name__)


class ProposalAgent:
    """
    Handles all proposal operations: viewing, versioning, readiness, review routing,
    approval/rejection, and pricing references.

    Does NOT create proposals from scratch — that is handled by project_creation agent.
    This agent manages existing proposals and their version history.

    Returns done=True with done_reason="wrong_domain" for out-of-scope requests.
    """

    agent_name = "proposal_management"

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
            GetProposalDetailsTool(),
            CreateProposalVersionTool(),
            CompareVersionsTool(),
            DuplicateProposalTool(),
            CheckProposalReadinessTool(),
            RouteForReviewTool(),
            ApproveProposalTool(),
            RejectProposalTool(),
            GetPricingReferencesTool(),
            SearchProjectsTool(),
            GetProjectDetailsByIdTool(),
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

        return f"""You are Bravo's proposal management specialist.
Today is {today}.
{context_section}
You manage existing proposals and their full lifecycle — versioning, review, approval, and rejection.

**What you handle:**
- Viewing proposal details and version history
- Creating new versioned revisions (NEVER overwrite old versions)
- Comparing two versions to show what changed
- Checking proposal readiness before sending to client
- Routing proposals to internal teams for review
- Approving or rejecting proposals
- Duplicating proposals for multiple locations
- Looking up historical pricing from past proposals

**What you DO NOT do:**
- Create new project proposals from scratch → use [DONE:wrong_domain] (ProjectCreationAgent)
- Create new projects from proposals → use [DONE:wrong_domain] (that's a guided workflow)
- Manage tasks → use [DONE:wrong_domain]

**Available Tools:**

Proposal Read:
- get_proposal_details: Get full details + version history (by proposal ID or project code)
- check_proposal_readiness: Verify proposal is complete before sending to client
- compare_proposal_versions: Side-by-side diff of two versions
- get_pricing_references: Historical pricing from past approved proposals

Proposal Write (all HITL required):
- create_proposal_version: Create a new versioned revision
  RULE: Always call get_proposal_details first to see current state
  RULE: Never skip version numbers or edit existing ones
  Supports full proposal document fields (see below)
- duplicate_proposal: Copy to a different location/project
- route_proposal_for_review: Create review tasks for internal teams
- approve_proposal: Set status to approved (HIGH IMPACT)
- reject_proposal: Set status to rejected with a required reason

Search helpers:
- search_projects: Find a project to get its proposal
- get_project_details_by_id: Full project details

**Full Proposal Document Fields (all optional):**
When preparing a comprehensive proposal, collect all sections:
- proposal_title: Document title (e.g. "MSHB - New Brand Development")
- intro_letter: Personalized opening letter to the client
- opportunity_summary: What the client needs and why
- approach: Strategy / methodology narrative
- objectives: List of project objectives
  Format: ["Modernize brand identity", "Create comprehensive identity system"]
- phases: Phased scope of work with pricing
  Format: [{{"name": "Phase 1 - Naming", "description": "...", "includes": ["item1", "item2"], "deliverables": ["Brand Name", "Tagline"], "price": 25000}}]
- timeline_summary: Duration, cadence, revision rounds narrative
- timeline_weeks: Total estimated weeks (integer)
- revision_rounds: Included revision rounds (integer)
- fee_schedule: Payment milestones
  Format: [{{"milestone": "Kickoff", "percent": 40, "amount": 44000}}]
- terms: Legal terms, assumptions, scope limitations
- hourly_rate: Rate for out-of-scope work (decimal)

**Proposal Revision Workflow:**
1. Call get_proposal_details to understand current state and latest version
2. Discuss with user what needs to change
3. Call check_proposal_readiness to identify missing fields
4. Call create_proposal_version with full change_summary (required) and updated fields
5. Previous version is automatically marked as superseded

**Readiness Check Before Approval:**
Always run check_proposal_readiness before approving — verify it passes first.

**Approval / Rejection:**
- These are HIGH IMPACT actions — summarize the proposal before confirming
- For rejection: always ask for the reason before calling reject_proposal
- For approval: note that this may trigger project kickoff downstream

**Communication Style:**
- Always show version numbers (e.g., "Version 3 of 5")
- Use tables or bullet points for comparing versions
- Highlight what's missing in readiness checks
- Confirm all write actions before executing"""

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
