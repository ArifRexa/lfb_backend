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
from ai_agents.prompts.vault_usage import VAULT_USAGE_PROMPT
from ai_agents.prompts.voice import get_voice_prompt
from ai_agents.tools.shared_registry import get_shared_tools_for_agent

from django.conf import settings
from langchain_openai import ChatOpenAI
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langchain.tools import BaseTool

from ai_agents.utils.messages import (
    sanitize_messages,
    limit_message_history,
    MAX_HISTORY_DEFAULT,
    MAX_HISTORY_WITH_TOOLS,
)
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

from ai_agents.agents.delegation_mixin import classify_response
from ai_agents.tools.agent_handoff import get_handoff_tools_for_agent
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
        # Merge universal (vault) + agent-scoped shared read tools so the LLM can see them.
        self.tools = self.tools + [
            t for t in get_shared_tools_for_agent(self.agent_name)
            if t.name not in {tool.name for tool in self.tools}
        ]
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
        ] + get_handoff_tools_for_agent(self.agent_name)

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

**Smart Delegation (CRITICAL — use instead of telling user you can't help):**
When the user needs something from another domain, delegate seamlessly:
- "client info" → [DELEGATE:client_management] <user's request>
- "opportunity details" → [DELEGATE:opportunity_management] <user's request>
- "project details" → [DELEGATE:project_management] <user's request>
- "create a task" → [DELEGATE:task_management] <user's request>

After delegation completes, you will automatically resume with the updated context.
NEVER tell the user "I can't help" — ALWAYS delegate to the right specialist.
If truly unsure which specialist, use [DONE:wrong_domain] as a fallback.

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
            messages.insert(0, SystemMessage(content=get_voice_prompt() + self._get_system_prompt(state) + VAULT_USAGE_PROMPT))

        messages = limit_message_history(messages, max_messages=MAX_HISTORY_DEFAULT)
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
            messages.insert(0, SystemMessage(content=get_voice_prompt() + self._get_system_prompt(state) + VAULT_USAGE_PROMPT))

        messages = limit_message_history(messages, max_messages=MAX_HISTORY_WITH_TOOLS)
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


    def _classify_response(self, ai_message: AIMessage, state: dict) -> dict:
        """Classify the LLM response into the standard decision format."""
        return classify_response(ai_message, state, self.agent_name)
