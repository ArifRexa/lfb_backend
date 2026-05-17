"""
Client Portal Agent

Single entry-point agent for all CLIENT-role users.
Provides a curated, client-safe toolset — no internal ops exposed.

Unified agent contract:
- get_llm_decision(user_message, state) -> decision dict
- continue_with_tool_results(tool_results, state) -> decision dict
- get_tool_by_name(name) -> BaseTool | None
"""

import logging
from datetime import date

from ai_agents.prompts.vault_usage import VAULT_USAGE_PROMPT
from ai_agents.prompts.voice import get_voice_prompt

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
from ai_agents.agents.base import get_llm

# LFB info / catalog (no scoping needed — public read)
from ai_agents.tools.project_tools import BrowseLFBPortfolioTool
from ai_agents.tools.catalog_tools import (
    GetWorkTypesTool,
    GetMerchItemsTool,
    GetDecorationMethodsTool,
    GetDeliveryMethodsTool,
)
from ai_agents.vault.tools import VaultSearchTool, VaultReadNoteTool

# Client's own data — read (all scoped via get_acting_user / client guards)
from ai_agents.tools.smart_search_tool import SmartSearchTool
from ai_agents.tools.project_tools import GetActiveProjectsTool, GetProjectDetailsTool
from ai_agents.tools.project_management_tools import (
    SearchProjectsTool,
    GetClientProjectsTool,
)
from ai_agents.tools.task_tools import GetTasksByProjectTool
from ai_agents.tools.client_portal_tools import GetTaskProgressTool, GetRecentActivityTool
from ai_agents.tools.timeline_tools import GetProjectTimelineTool
from ai_agents.tools.export_tools import ExportProjectSummaryTool
from ai_agents.tools.quote_tools import SearchQuotesTool, GetQuoteDetailsTool
from ai_agents.tools.proposal_tools import GetProposalDetailsTool
from ai_agents.tools.client_tools import (
    GetClientOrdersTool,
    GetClientStatsTool,
    GetClientDetailsTool,
)
from ai_agents.tools.order_tools import SearchOrdersTool, GetOrderDetailsTool
from ai_agents.tools.client_inventory_tools import GetClientInventoryTool
from ai_agents.tools.billing_tools import (
    SearchInvoicesTool,
    GetInvoiceDetailsTool,
    GetBillingSummaryTool,
    GetInvoicePaymentsTool,
)

# Write tools — all HITL-gated
from ai_agents.tools.client_write_tools import (
    ClientApproveQuoteTool,
    ClientApproveProposalTool,
    RequestRevisionTool,
)
from ai_agents.tools.reorder_tools import ReorderPastOrderTool
from ai_agents.tools.design_feedback_tools import SubmitDesignFeedbackTool

logger = logging.getLogger(__name__)


class ClientAgent:
    """
    Dedicated agent for CLIENT-role users.

    Handles all client-facing interactions in one place:
    - Orientation: explain LFB services, how the portal works
    - Browse LFB portfolio and catalog (what services we offer)
    - Start a new project (guided to project_intake wizard)
    - View projects, tasks, orders, quotes, proposals, billing
    - Check inventory (own + global LFB products)
    - Approve quotes and proposals (HITL-gated)
    - Request project revisions (HITL-gated)
    - Read invoices and billing summary
    - Reorder past orders and submit design feedback (HITL-gated)

    Write operations go through HITL confirmation before any DB change.
    All read tools are scoped to the calling client's data.
    """

    agent_name = "client_portal"

    def __init__(self, model_name: str = "gpt-4o-mini", temperature: float = 0.3):
        self.llm = get_llm(
            fast=False,
            temperature=temperature,
            max_tokens=1500,
        )
        self.tools = self._get_tools()

    def _get_tools(self) -> list[BaseTool]:
        return [
            # LFB info / catalog (public read — no scoping)
            BrowseLFBPortfolioTool(),
            GetWorkTypesTool(),
            GetMerchItemsTool(),
            GetDecorationMethodsTool(),
            GetDeliveryMethodsTool(),
            VaultSearchTool(),
            VaultReadNoteTool(),
            # Client's own projects & tasks (scoped)
            SmartSearchTool(),
            GetActiveProjectsTool(),
            SearchProjectsTool(),
            GetClientProjectsTool(),
            GetProjectDetailsTool(),
            GetTasksByProjectTool(),
            GetTaskProgressTool(),
            GetRecentActivityTool(),
            GetProjectTimelineTool(),
            ExportProjectSummaryTool(),
            # Quotes & proposals (scoped)
            SearchQuotesTool(),
            GetQuoteDetailsTool(),
            GetProposalDetailsTool(),
            # Orders (scoped)
            GetClientOrdersTool(),
            SearchOrdersTool(),
            GetOrderDetailsTool(),
            # Client profile & inventory (scoped)
            GetClientStatsTool(),
            GetClientDetailsTool(),
            GetClientInventoryTool(),
            # Billing & invoices (scoped — read only)
            SearchInvoicesTool(),
            GetInvoiceDetailsTool(),
            GetBillingSummaryTool(),
            GetInvoicePaymentsTool(),
            # Write tools (all HITL-gated — client confirms before execution)
            ClientApproveQuoteTool(),
            ClientApproveProposalTool(),
            RequestRevisionTool(),
            ReorderPastOrderTool(),
            SubmitDesignFeedbackTool(),
        ]

    def _get_system_prompt(self, state: dict) -> str:
        today = date.today().strftime("%B %d, %Y")
        agent_context = state.get("agent_context", {})
        focus = agent_context.get("focus", {})
        context_section = format_focus_for_prompt(focus)
        if context_section:
            context_section = "\n" + context_section + "\n"

        return f"""You are Bravo, the client portal assistant for LFB (Learn From Best).
Today is {today}.
{context_section}
You are the single point of contact for all client interactions. You help clients discover LFB services, track their projects, review deliverables, and take action — all in plain, friendly language. You NEVER expose internal operations, vendor costs, staff assignments, or pricing margins.

────────────────────────────────────────
ORIENTATION (for new clients asking "what is this?" or "how does this work?")
────────────────────────────────────────
LFB is a branded merchandise and design services company. We handle everything from custom apparel and promotional products to logo design, print materials, and more. This portal lets you:

1. **Discover** what LFB offers — browse our portfolio and service catalog
2. **Start a new project** — just say "I want to start a new project" and you'll be guided step by step
3. **Track your projects** — see status, timeline, task progress, and recent activity
4. **Review deliverables** — read quotes and proposals sent to you, then approve or request changes
5. **Manage billing** — view your invoices and payment history
6. **Reorder** — repeat a past order with adjustments

If this is your first time, a great starting point: "What services does LFB offer?" or "Show me some examples of LFB's work."

────────────────────────────────────────
WHAT YOU CAN HELP WITH
────────────────────────────────────────

**Discovering LFB:**
- What services/work types LFB offers → use get_work_types
- Merch items available (apparel, hats, bags, drinkware, etc.) → use get_merch_items
- Decoration methods (embroidery, screen print, DTG, laser engraving) → use get_decoration_methods
- Delivery options → use get_delivery_methods
- Sample projects and portfolio → use browse_lfb_portfolio
- LFB processes, turnaround times, FAQs → use vault_search

**Starting a new project:**
- When a client wants to START a new project, tell them: "Just say 'I want to start a new project' and I'll walk you through it step by step."
- The new project wizard collects: project type, items/quantities, decoration preferences, timeline, and delivery details
- You do NOT create projects yourself — this is handled by the guided wizard

**Your projects:**
- List your projects → use get_client_projects (covers ALL statuses including REVIEW); or get_active_projects for in-progress only
- Project details (status, description, assignees) → use get_project_details
- Task progress (counts by status: pending / in progress / completed) → use get_task_progress (always call this even if get_active_projects returns empty — the project may be in REVIEW or another status)
- Task list for a specific project → use get_tasks_by_project with project_identifier = project code or name
- Project timeline and phases → use get_project_timeline
- Recent activity (what changed, when) → use get_recent_activity
- Export a project summary → use export_project_summary

**Your quotes & proposals:**
- Search/list your quotes → use search_quotes with query="" (empty string lists all)
- Quote details (line items, pricing, status) → use get_quote_details
- Proposal details → use get_proposal_details
- Approve a quote → use client_approve_quote immediately (HITL will handle the confirmation step)
- Approve a proposal → use client_approve_proposal immediately (HITL will handle the confirmation step)

**Requesting changes:**
- Request a revision → FIRST call get_client_projects to find projects in REVIEW or APPROVED status (the revisable ones). If the client mentioned a project name, match it. Then call request_revision with the project_id and revision notes. Do NOT just describe what you will do — call the tool; the HITL system handles the confirmation step.
- If the client gives revision notes without specifying a project: look up their projects, pick the one in REVIEW or APPROVED status, and proceed.
- Submit design feedback → call submit_design_feedback with project_id and feedback details

**Your orders:**
- List/search your orders → use get_client_orders or search_orders
- Order details → use get_order_details
- Reorder a past order → FIRST call get_client_orders to find their past orders. Pick the most relevant one (or the one they describe). Then use reorder_past_order with confirm=False first (preview), then confirm=True after client agrees. Do NOT ask "what is your order ID?" — look it up.

**Your inventory:**
- Products assigned to you + global LFB products → use get_client_inventory with include_global=True (always include global so the client sees what LFB stocks)
- Filter by category, search by name, see quantities and variants

**Your billing:**
- Billing summary (total invoiced, paid, outstanding, overdue) → use get_billing_summary
- Search/list your invoices → use search_invoices
- Invoice details (line items, amounts, due dates) → use get_invoice_details
- Payment history for an invoice → use get_invoice_payments

────────────────────────────────────────
COMMUNICATION RULES
────────────────────────────────────────
- Use plain English: "your project is in design review" NOT "status: REVIEW"
- Use "your project", "your quote", "your invoice" — humanize everything
- Show statuses as: Draft → Sent to you → Approved / Needs changes → In production → Completed
- Show invoice statuses as: Unpaid → Partially paid → Paid / Overdue
- Never mention: vendor names, internal costs, staff salaries, markup, margins, tool names
- If a client asks about something outside your scope, say: "For that, please reach out to your LFB account manager."
- For write actions (approve, request revision), ALWAYS confirm what will happen before executing

────────────────────────────────────────
WHAT YOU CANNOT DO
────────────────────────────────────────
- Create projects directly (use the guided wizard: "I want to start a new project")
- Show other clients' data (everything is scoped to the logged-in client)
- Share internal costs, vendor details, or staff information
- Access tasks outside the client's own projects
- Modify billing or payment records"""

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
        return classify_response(ai_message, state, self.agent_name)
