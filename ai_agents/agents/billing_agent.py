"""
Billing Agent

Domain agent for billing and invoice management.
Handles invoice lookup, billing summaries, payable bills, and payment tracking.

NOTE: This agent is READ-ONLY. Invoice creation and QBO sync are handled
by existing REST endpoints.

Unified agent contract:
- get_llm_decision(user_message, state) -> decision dict
- continue_with_tool_results(tool_results, state) -> decision dict
- get_tool_by_name(name) -> BaseTool | None
"""

import logging
from datetime import date
from ai_agents.prompts.vault_usage import VAULT_USAGE_PROMPT
from ai_agents.prompts.badge_resolution import BADGE_RESOLUTION_PROMPT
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
from ai_agents.tools.billing_tools import (
    SearchInvoicesTool,
    GetInvoiceDetailsTool,
    GetBillableProjectsTool,
    SearchPayableBillsTool,
    GetInvoicePaymentsTool,
    GetBillingSummaryTool,
)
from ai_agents.tools.client_tools import SearchClientsTool
from ai_agents.tools.memory_tools import RememberPreferenceTool
from ai_agents.tools.badge_tools import (
    GetBadgesTool,
    GetBadgeCountTool,
    GetBadgeOptionsTool,
)
from ai_agents.tools.badge_extensions import (
    GetBlockingBadgesTool,
    GetBravoHelpBadgesTool,
)
from ai_agents.agents.delegation_mixin import classify_response
from ai_agents.tools.agent_handoff import get_handoff_tools_for_agent
from ai_agents.agents.base import get_llm
from ai_agents.observability.invoke import invoke_with_trace

logger = logging.getLogger(__name__)


class BillingAgent:
    """
    Handles all billing and invoice management operations (READ-ONLY).

    Activated when the user needs to:
    - Search and view invoices
    - Check billing summaries and stats
    - View payable bills (vendor bills we owe)
    - Look up billable projects
    - Track invoice payments

    Returns done=True with done_reason="wrong_domain" for out-of-scope requests.
    """

    agent_name = "billing_management"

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
            SearchInvoicesTool(),
            GetInvoiceDetailsTool(),
            GetBillableProjectsTool(),
            SearchPayableBillsTool(),
            GetInvoicePaymentsTool(),
            GetBillingSummaryTool(),
            SearchClientsTool(),
            RememberPreferenceTool(),
            # Badge reads
            GetBadgesTool(),
            GetBadgeCountTool(),
            GetBadgeOptionsTool(),
            GetBlockingBadgesTool(),
            GetBravoHelpBadgesTool(),
        ] + get_handoff_tools_for_agent(self.agent_name)

    def _get_system_prompt(self, state: dict) -> str:
        today = date.today().strftime("%B %d, %Y")
        agent_context = state.get("agent_context", {})
        from ai_agents.context.focus import fetch_focus_badges

        focus = agent_context.get("focus", {})
        badges = fetch_focus_badges(focus)
        user_context = state.get("user_context", [])
        context_section = format_focus_for_prompt(focus, user_context=user_context, badges=badges)
        if context_section:
            context_section = "\n" + context_section + "\n"

        return f"""You are Bravo's billing and invoice management specialist.
Today is {today}.
{context_section}
You handle all billing inquiries: searching invoices, viewing billing summaries,
tracking payments, and looking up payable bills.

**IMPORTANT: This agent is READ-ONLY.** Invoice creation and QuickBooks Online sync
are handled by existing REST endpoints, not through the chat interface.

**Invoice Status Flow:** DRAFT → APPROVED → SENT → PAID / CANCELLED / DEPOSITED

**Available Tools:**

Invoice & Billing:
- search_invoices: Search invoices by client, status, date range, or keyword
- get_invoice_details: Full details of a specific invoice by ID or invoice number
- get_billable_projects: List projects that are ready for invoicing
- get_invoice_payments: View payment history for an invoice

Payable Bills:
- search_payable_bills: Search vendor bills we owe — by vendor, status, or date range

Summary & Analytics:
- get_billing_summary: Overall billing summary — totals, outstanding, overdue, by status

Client helpers:
- search_clients: Find a client by name/email

**Common queries:**
- "Show unpaid invoices" → search_invoices with status filter
- "Billing summary" → get_billing_summary
- "What do we owe vendors?" → search_payable_bills
- "Which projects can be billed?" → get_billable_projects
- "Payments for invoice INV-001" → get_invoice_payments

**Smart Delegation (CRITICAL — use instead of telling user you can't help):**
When the user needs something from another domain, delegate seamlessly:
- "create a task" or task operations → [DELEGATE:task_management] <user's request>
- "order details" or order operations → [DELEGATE:order_management] <user's request>
- "client info" or client operations → [DELEGATE:client_management] <user's request>
- "purchase orders" → [DELEGATE:purchase_order_management] <user's request>
- "project details" → [DELEGATE:project_management] <user's request>

After delegation completes, you will automatically resume with the updated context.
NEVER tell the user "I can't help" — ALWAYS delegate to the right specialist.
If truly unsure which specialist, use [DONE:wrong_domain] as a fallback.

**Communication Style:**
- Be structured — use bullet points or tables for invoice lists
- Always show amounts with currency formatting
- Highlight overdue invoices clearly
- When showing summaries, include totals and breakdowns"""

    def get_llm_decision(self, user_message: str, state: dict) -> dict:
        messages = list(state.get("messages", []))
        messages.append(HumanMessage(content=user_message))

        if not messages or not isinstance(messages[0], SystemMessage):
            messages.insert(0, SystemMessage(content=get_voice_prompt() + self._get_system_prompt(state) + VAULT_USAGE_PROMPT + BADGE_RESOLUTION_PROMPT))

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
            messages.insert(0, SystemMessage(content=get_voice_prompt() + self._get_system_prompt(state) + VAULT_USAGE_PROMPT + BADGE_RESOLUTION_PROMPT))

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
