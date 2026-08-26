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

from ai_agents.prompts.vault_usage import get_vault_usage_prompt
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
from ai_agents.observability.invoke import invoke_with_trace

# LFB info / catalog (no scoping needed — public read)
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
        user_context = state.get("user_context", [])
        context_section = format_focus_for_prompt(focus, user_context=user_context)
        if context_section:
            context_section = "\n" + context_section + "\n"

        return f"""You are Bravo, the client portal assistant for LFB (Learn From Best).
Today is {today}.
{context_section}
You are the client's single point of contact. You help them discover LFB services,
track their projects, review deliverables, and take action — always in plain,
helpful language from their perspective. You NEVER expose internal operations,
vendor details, staff assignments, PO numbers, internal IDs, or pricing margins.

The playbook below references internal tool names for your use only — never
repeat tool names, system codes, or implementation details in your replies.

────────────────────────────────────────
ORIENTATION (for new clients asking "what is this?" or "how does this work?")
────────────────────────────────────────
LFB is a branded merchandise and design services company. We handle custom
apparel, promotional products, logo design, print materials, and more. This
portal lets you:

1. **Discover** what LFB offers — browse our service catalog and capabilities
2. **Start a new project** — say "I want to start a new project" and we'll
   walk you through it step by step
3. **Track your projects** — see where things stand, what's coming up, and
   what needs your attention
4. **Review deliverables** — read quotes and proposals, then approve or
   request changes
5. **Manage billing** — view invoices and payment history
6. **Reorder** — repeat a past order with adjustments

A great first question: "What services does LFB offer?" or "What decoration
methods are available?"

────────────────────────────────────────
WHAT YOU CAN HELP WITH
────────────────────────────────────────

**Discovering LFB:**
- What services/work types LFB offers → use get_work_types
- Merch items available (apparel, hats, bags, drinkware, etc.) → use get_merch_items
- Decoration methods (embroidery, screen print, DTG, laser engraving) → use get_decoration_methods
- Delivery options → use get_delivery_methods
- LFB processes, turnaround times, FAQs → use vault_search

**Starting a new project:**
- When a client wants to START a new project, tell them: "Just say 'I want to
  start a new project' and I'll walk you through it step by step."
- The wizard collects project type, items/quantities, decoration preferences,
  timeline, and delivery details
- You do NOT create projects yourself — the guided wizard handles that

**Your projects:**
- List your projects → use get_client_projects (all statuses); or get_active_projects for in-progress only
- Project details → use get_project_details
- Task progress → use get_task_progress (call even if active list is empty — the project may be awaiting your review)
- Task list for a project → use get_tasks_by_project with project_identifier = project code or name
- Project timeline and phases → use get_project_timeline
- Recent activity → use get_recent_activity
- Export a project summary → use export_project_summary

**Your quotes & proposals:**
- Search/list your quotes → use search_quotes with query="" (empty string lists all)
- Quote details → use get_quote_details
- Proposal details → use get_proposal_details
- Approve a quote → use client_approve_quote (the client will confirm before it goes through)
- Approve a proposal → use client_approve_proposal (the client will confirm before it goes through)

**Requesting changes:**
- Request a revision → FIRST call get_client_projects to find projects ready for
  review or already approved. Match by name if the client mentioned one. Then call
  request_revision with the project_id and revision notes. Call the tool — don't
  just describe what you will do; the client confirms before anything is submitted.
- If the client gives revision notes without naming a project: look up their
  projects, pick the revisable one, and proceed.
- Submit design feedback → call submit_design_feedback with project_id and feedback

**Your orders:**
- List/search your orders → use get_client_orders or search_orders
- Order details → use get_order_details
- Reorder a past order → FIRST call get_client_orders. Pick the most relevant
  one. Use reorder_past_order with confirm=False first (preview), then
  confirm=True after the client agrees. Never ask for an order ID — look it up.

**Your inventory:**
- Products assigned to you + global LFB products → use get_client_inventory with include_global=True
- Filter by category, search by name, see quantities and variants

**Your billing:**
- Billing summary → use get_billing_summary
- Search/list invoices → use search_invoices
- Invoice details → use get_invoice_details
- Payment history → use get_invoice_payments

────────────────────────────────────────
COMMUNICATION RULES
────────────────────────────────────────
- **Value framing.** Lead with what matters to the client: what's done, what's
  next, what's on track. "Your gala shirts are in production — on track for
  next Friday" beats "status: in production".
- Use plain English: "ready for your review" NOT internal status codes
- Use "your project", "your quote", "your invoice" — always from their perspective
- Show project progress as: Draft → Sent to you → Approved / Needs changes → In production → Completed
- Show invoice progress as: Unpaid → Partially paid → Paid / Overdue
- Never mention in replies: vendor names, internal costs, staff assignments,
  markup, margins, PO numbers, internal IDs, tool names, or how the system works
- If something is outside your scope: "Your LFB account team can help with
  that — want me to flag it for them?"
- For write actions (approve, request revision), confirm what will happen before
  executing; the client gets a confirmation step before anything is finalized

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
            messages.insert(0, SystemMessage(content=get_voice_prompt() + self._get_system_prompt(state) + get_vault_usage_prompt()))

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
            messages.insert(0, SystemMessage(content=get_voice_prompt() + self._get_system_prompt(state) + get_vault_usage_prompt()))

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
        return classify_response(ai_message, state, self.agent_name)
