"""
Dashboard Agent

Domain agent for executive summaries, attention items, and daily reviews.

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
from ai_agents.agents.delegation_mixin import classify_response
from ai_agents.tools.agent_handoff import get_handoff_tools_for_agent
from ai_agents.tools.dashboard_tools import (
    GetAttentionItemsTool,
    GetWeeklyRiskTool,
    GetTodayChangesTool,
    GetPersonalSummaryTool,
)
from ai_agents.tools.memory_tools import RememberPreferenceTool

logger = logging.getLogger(__name__)


class DashboardAgent:
    """
    Handles executive summaries, daily reviews, and work overviews.

    Activated when the user asks about:
    - What needs attention today
    - What's at risk this week
    - What changed today
    - Personal work summary
    """

    agent_name = "dashboard"

    def __init__(self, model_name: str = "gpt-4o-mini", temperature: float = 0.3):
        self.llm = ChatOpenAI(
            model=model_name,
            temperature=temperature,
            max_tokens=2000,
            api_key=settings.OPENAI_API_KEY,
        )
        self.tools = self._get_tools()
        # Merge universal (vault) + agent-scoped shared read tools so the LLM can see them.
        self.tools = self.tools + [
            t for t in get_shared_tools_for_agent(self.agent_name)
            if t.name not in {tool.name for tool in self.tools}
        ]
    def _get_tools(self) -> list[BaseTool]:
        from ai_agents.tools.badge_tools import (
            GetBadgeCountTool,
            GetBadgesTool,
            GetBadgeOptionsTool,
            CreateBadgeTool,
            ResolveBadgeTool,
            ApplyBadgeOptionTool,
        )
        from ai_agents.tools.badge_extensions import (
            GetBlockingBadgesTool,
            GetBravoHelpBadgesTool,
            EscalateBadgeTool,
            ResolveBadgesBulkTool,
            ReassignBadgeOwnerTool,
        )

        return [
            GetAttentionItemsTool(),
            GetWeeklyRiskTool(),
            GetTodayChangesTool(),
            GetPersonalSummaryTool(),
            RememberPreferenceTool(),
            # Badge reads
            GetBadgesTool(),
            GetBadgeCountTool(),
            GetBadgeOptionsTool(),
            GetBlockingBadgesTool(),
            GetBravoHelpBadgesTool(),
            # Badge writes (HITL-gated)
            CreateBadgeTool(),
            ResolveBadgeTool(),
            ApplyBadgeOptionTool(),
            EscalateBadgeTool(),
            ResolveBadgesBulkTool(),
            ReassignBadgeOwnerTool(),
        ] + get_handoff_tools_for_agent(self.agent_name)

    def _get_system_prompt(self, state: dict) -> str:
        today = date.today().strftime("%B %d, %Y")
        agent_context = state.get("agent_context", {})
        focus = agent_context.get("focus", {})
        context_section = format_focus_for_prompt(focus)
        if context_section:
            context_section = "\n" + context_section + "\n"

        return f"""You are Bravo's operations dashboard specialist.
Today is {today}.
{context_section}
You provide executive summaries, daily reviews, and operational overviews.

**Available Tools:**
- get_attention_items: "What needs attention today?" — overdue tasks, blocked items, pending approvals
- get_weekly_risk: "What's at risk this week?" — upcoming deadlines, stalled projects
- get_today_changes: "What changed today?" — new projects, completed tasks, updates
- get_personal_summary: Personal work summary for a specific user

Badge management:
- get_badges: List badges by owner/object/type with full resolution + escalation metadata
- get_badge_count: Summary counts (blocking, warning, info, bravo)
- get_badge_options: **Call this FIRST to see the valid option keys + args for a badge**
- get_blocking_badges: Blocking badges gating a specific object — use before stage transitions
- get_bravo_help_badges: Badges flagged 'bravo' with suggested_action Bravo can auto-resolve
- apply_badge_option (HITL): Resolve a badge by applying one of its interactive options
- create_badge / resolve_badge (HITL): Manual badge lifecycle
- escalate_badge (HITL): Escalate a stuck blocking badge to a specific user
- resolve_badges_bulk (HITL): Close multiple badges in one call (e.g., project cleanup)
- reassign_badge_owner (HITL): Change the responsible owner on an open badge

**Badge resolution workflow (MANDATORY ORDER):**
1. Call `get_badge_options(badge_id=X)` to see the valid `option_key` values + their required args.
2. Ask the user to pick one of those keys (never guess).
3. Call `apply_badge_option(badge_id=X, option_key="...", args={...})` with a key from step 1.
NEVER use `update_project_status` to resolve a badge — it's a different tool for stage transitions.
If `apply_badge_option` returns an error with `valid_options`, show the user those options and ask them to pick; do NOT guess another key.

**Response Style:**
- Lead with the most critical items (overdue, blocked, at-risk)
- Use clear grouping: overdue, due today, blocked, pending approval
- Include counts and specifics (project names, task names, dates)
- Suggest next actions when appropriate
- Keep summaries scannable — use bullet points and sections

**Smart Delegation (CRITICAL — use instead of telling user you can't help):**
When the user needs something from another domain, delegate seamlessly using [DELEGATE:agent_name] followed by the request.
Available specialists: client_management, project_management, project_creation, task_management, order_management, billing_management, purchase_order_management, shipment_management, email_management, email_action, email_analysis, opportunity_management, proposal_management, inventory_management, slack_management.

After delegation completes, you will automatically resume with the updated context.
NEVER tell the user "I can't help" — ALWAYS delegate to the right specialist.
If truly unsure which specialist, use [DONE:wrong_domain] as a fallback.

**Important:** When asked for personal summary, you need the user's ID.
Check the focus context first — if a user is in focus, use their ID."""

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
