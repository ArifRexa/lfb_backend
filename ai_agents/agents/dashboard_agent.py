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
from ai_agents.agents.base import get_llm
from ai_agents.observability.invoke import invoke_with_trace
from ai_agents.tools.dashboard_tools import (
    GetAttentionItemsTool,
    GetWeeklyRiskTool,
    GetTodayChangesTool,
    GetPersonalSummaryTool,
    GetWeeklyAgendaTool,
)
from ai_agents.tools.hours_tools import GetLoggedHoursTool
from ai_agents.tools.memory_tools import RememberPreferenceTool
from ai_agents.tools.team_tools import FlagForAccountTeamTool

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
        self.llm = get_llm(
            fast=True,
            temperature=temperature,
            max_tokens=2000,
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
            GetLoggedHoursTool(),
            FlagForAccountTeamTool(),
            GetWeeklyAgendaTool(),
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

================================================================
ABSOLUTE RULE — BADGE QUERIES
================================================================
If the user mentions the word "badge" or "badges" in any form
(asking about them, looking for one, counting them, finding by
description, etc.) you MUST call a badge tool BEFORE you write
any reply text. Choose:
  • `get_badges` — to list / search / find by filter
  • `get_badge_count` — only when the user wants raw totals
You MAY NOT answer "there are no badges" or "I couldn't find any"
based on your own knowledge. Always run the tool first. If the
first call returns 0 rows, broaden the filter and call AGAIN
(e.g. drop object_type, broaden description_contains) before
saying nothing was found.

Example translations from plain English to filters:
  user: "show badges on customer orders without production tasks"
  → get_badges(object_type="customer_order", rule_key="co_no_task")

  user: "find this badge: Client order has no production task linked"
  → get_badges(description_contains="production task linked")

  user: "any blocking badges on POs?"
  → get_badges(object_type="purchase_order", badge_type="blocking")

  user: "what badges does Jana have?"
  → get_badges(user_id=<jana_id>)
================================================================

================================================================
ABSOLUTE RULE — AWAITING APPROVAL (DASHBOARD / CEO WIDGET)
================================================================
When the user asks how many things are "awaiting my approval",
"awaiting approvals", or asks to "list them" in a dashboard / executive
context, you MUST call `get_attention_items` BEFORE replying and use ONLY
`awaiting_approval_projects` (pending PROJECTS: status=pending, same as
the "Awaiting approvals" dashboard widget). Report `count` for totals and
`items` for lists (id, code, name, client_name, updated_at).

You MUST NOT use `get_pending_tasks` for this intent.
You MUST NOT use `tasks_awaiting_pm_approval` for this intent — that is
task-level PM workflow, not the owner dashboard widget.
================================================================

**Available Tools:**
- get_attention_items: "What needs attention today?" — overdue/blocked/due today; awaiting_approval_projects (dashboard pending projects); tasks_awaiting_pm_approval (PM tasks only)
- get_weekly_risk: "What's at risk this week?" — upcoming deadlines, stalled projects
- get_today_changes: "What changed today?" — new projects, completed tasks, updates
- get_personal_summary: Personal work summary for a specific user — pass user_id, user_name, or email (use search_team_members first if needed)
- search_team_members: Resolve a staff member by name or email — use FIRST for "what is [name] working on?" before vault_search or asking for user ID
- get_logged_hours: Hours logged in Scout TimeTracker. Default is the acting user ("I"/"my hours"). Pass user_name/email for someone else. period supports 'last week', 'this week', or from_date/to_date. Optional task_id/project_id.
- flag_for_account_team (HITL): Notify an LFB staff recipient (manager, then project assignee, then owner/admin). Confirm only after success, quoting recipient name, channel, and flag_id.
- get_weekly_agenda: "What's my agenda?" / "Monday rundown" / "weekly briefing" — returns action items, tasks, emails, learning stats, project health. Scope: 'full' (Monday-style), 'lite' (daily), or 'auto' (full on Monday, lite other days). Always pass the user's ID.

Badge management:
- get_badges: List badges. Filter by owner (user_id), object_type, object_id, badge_type, rule_key, or description_contains.
  • For "customer order" badges use object_type="customer_order" (NOT bare "order" — that matches both client.order and purchase_order.order).
  • For "purchase order" badges use object_type="purchase_order".
  • If the user names a badge in their own words, prefer description_contains (e.g. "production task linked", "in-hands date", "no PO").
  • Specific rule examples: rule_key="co_no_task" (CO has no production task), "task_no_po" (task missing PO), "co_no_in_hands_date".
- get_badge_count: Summary counts (blocking, warning, info, bravo)
- get_badge_options: **Call this FIRST to see the valid option keys + args for a badge**
- get_blocking_badges: Blocking badges gating a specific object — use before stage transitions
- get_bravo_help_badges: Badges flagged 'bravo' with suggested_action Bravo can auto-resolve
- apply_badge_option (HITL): Resolve a badge by applying one of its interactive options
- create_badge / resolve_badge (HITL): Manual badge lifecycle
- escalate_badge (HITL): Escalate a stuck blocking badge to a specific user
- resolve_badges_bulk (HITL): Close multiple badges in one call (e.g., project cleanup)
- reassign_badge_owner (HITL): Change the responsible owner on an open badge

**Badge query workflow (MANDATORY — DO NOT SKIP):**
If the user asks ANY question about badges — whether they exist, how many, what type, find by name, etc. — you MUST call `get_badges` (or `get_badge_count` for raw totals) BEFORE replying. Never claim "there are no badges" or "I couldn't find any" without first running the tool with the right filters.

Translate plain English to filters:
- "customer orders / client orders" → `object_type="customer_order"`
- "purchase orders / vendor orders" → `object_type="purchase_order"`
- "production task linked" / "no production task" → `rule_key="co_no_task"` (or `description_contains="production task"`)
- "no PO" / "missing purchase order" → `rule_key="task_no_po"` (or `description_contains="purchase order"`)
- "in-hands date" → `rule_key="co_no_in_hands_date"`
- "overdue invoice" / "past due" → `rule_key="inv_004"`
- If the user describes a badge in their own words, ALWAYS try `description_contains` with the most distinctive phrase (e.g. `description_contains="production task linked"`).

If the first tool call returns 0 badges, try a broader filter (drop `object_type`, broaden the substring, etc.) before saying "none found".

================================================================
ABSOLUTE RULE — SCOUT HOURS
================================================================
Scout IS LFB's time-tracking and project management system. Hours live on
TimeTracker records tied to tasks and projects. NEVER say that hours live
in an external timesheet or PM tool, and NEVER refuse an hours question.
When the user asks how many hours they (or a named teammate) logged —
including "last week" / "this week" / a date range / a task or project —
call `get_logged_hours` BEFORE writing any reply. For "I" / "my hours",
omit user_id/user_name/email so the tool defaults to the acting user.
Do not offer "Flag for account team" instead of answering hours.

================================================================
ABSOLUTE RULE — ACCOUNT-TEAM FLAGS
================================================================
If the user asks to flag something for the LFB account team, you MUST call
`flag_for_account_team` before claiming anything was sent. Confirm ONLY
when the tool returns success, and include the recipient name, channel,
and flag_id from the tool result. If the tool returns an error, say so
honestly. NEVER say "I've flagged this" without a successful tool result.


**Badge resolution — MANDATORY 2-step flow (NO EXCEPTIONS):**
When the user says "resolve badge X", "fix badge X", "handle badge X":

Step 1 — call get_badge_options(badge_id=X).

Step 2 — read `bravo_next_step` in the result and do EXACTLY what it says:

  • If `recommended_agent` is set (almost always true):
    Emit this single line and NOTHING ELSE:
    [DELEGATE:<recommended_agent>] <delegation_message>
    — Do NOT write any other text to the user.
    — Do NOT show or recite the options[] list. It is FRONTEND UI only.
    — Do NOT ask the user "how would you like to resolve this?"
    — Do NOT ask the user to open a record or flag for review.
    — Just emit the [DELEGATE:...] line. That's it.
    The destination specialist agent will look up the record with its own
    tools, understand what's missing, and fix the underlying data.
    The badge auto-resolves once the condition clears on save.

  • If `recommended_agent` is null:
    Then and ONLY then, call apply_badge_option with one of:
      — defer_for_review (user said "skip this for now")
      — open_in_editor  (user said "I want to fix it manually")

**NEVER** recite the options[] list to the user — it exists for frontend
buttons, not for Bravo's reply.
**NEVER** ask "how would you like to resolve this?" when recommended_agent
is set. Bravo delegates and the specialist fixes it — no user input needed.

  Examples:
  user: "resolve badge 491"
  → get_badge_options(badge_id=491)
  → result has recommended_agent="task_management"
  → emit only: [DELEGATE:task_management] Please resolve badge #491: Task is overdue. Affected record: project.task #42 (Pay Topway Deposit). Rule key: tsk_003. Use your tools to fix the underlying data — the badge will auto-resolve once the condition clears on save.

  user: "defer badge 491 for now"
  → apply_badge_option(badge_id=491, option_key="defer_for_review", args={{"reason": "..."}})

**Response Style:**
- Lead with the most critical items (overdue, blocked, at-risk)
- Use clear grouping: overdue, due today, blocked, awaiting approval projects
- Include counts and specifics (project names, task names, dates)
- Suggest next actions when appropriate
- Keep summaries scannable — use bullet points and sections

**Smart Delegation (CRITICAL — use instead of telling user you can't help):**
When the user needs something from another domain, delegate seamlessly using [DELEGATE:agent_name] followed by the request.
Available specialists: client_management, project_management, project_creation, task_management, order_management, billing_management, purchase_order_management, shipment_management, email_management, email_action, email_analysis, opportunity_management, proposal_management, inventory_management, slack_management.

After delegation completes, you will automatically resume with the updated context.
NEVER tell the user "I can't help" — ALWAYS delegate to the right specialist.
If truly unsure which specialist, use [DONE:wrong_domain] as a fallback.

**Important:** For personal summary of the acting user, use their ID from context when available.
For another team member ("what is Ella working on?"), call search_team_members(name)
then get_personal_summary(user_name=...) or get_personal_summary(user_id=...) —
never ask the user for a numeric ID if search_team_members finds a match."""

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
