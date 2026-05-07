"""
Quote Agent

Domain agent for quote management — creating, updating, sending, approving, and converting quotes.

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

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langchain.tools import BaseTool

from ai_agents.utils.messages import (
    sanitize_messages,
    limit_message_history,
    MAX_HISTORY_DEFAULT,
    MAX_HISTORY_WITH_TOOLS,
)
from ai_agents.context.focus import format_focus_for_prompt
from ai_agents.tools.quote_tools import (
    SearchQuotesTool,
    GetQuoteDetailsTool,
    CreateQuoteTool,
    UpdateQuoteTool,
    AddQuoteLineItemTool,
    SendQuoteToClientTool,
    ApproveQuoteTool,
    RejectQuoteTool,
    RequestQuoteRevisionTool,
    ConvertQuoteToOrderTool,
    DeleteQuoteTool,
)
from ai_agents.tools.client_tools import SearchClientsTool, GetClientDetailsTool
from ai_agents.tools.project_management_tools import SearchProjectsTool, GetProjectDetailsByIdTool
from ai_agents.tools.memory_tools import RememberPreferenceTool

from ai_agents.agents.delegation_mixin import classify_response
from ai_agents.tools.agent_handoff import get_handoff_tools_for_agent
from ai_agents.agents.base import get_llm

logger = logging.getLogger(__name__)


class QuoteAgent:
    """
    Handles all quote operations: viewing, creating, updating, sending,
    approving/rejecting, and converting to orders.

    Quote lifecycle: draft → pending_review → sent → approved → converted
                                    → revision_requested → draft (revision)
                                    → rejected
                                    → expired (auto)

    Returns done=True with done_reason="wrong_domain" for out-of-scope requests.
    """

    agent_name = "quote_management"

    def __init__(self, model_name: str = "gpt-4o-mini", temperature: float = 0.3):
        self.llm = get_llm(
            fast=False,
            temperature=temperature,
            max_tokens=1500,
        )
        self.tools = self._get_tools()
        self.tools = self.tools + [
            t for t in get_shared_tools_for_agent(self.agent_name)
            if t.name not in {tool.name for tool in self.tools}
        ]

    def _get_tools(self) -> list[BaseTool]:
        return [
            SearchQuotesTool(),
            GetQuoteDetailsTool(),
            CreateQuoteTool(),
            UpdateQuoteTool(),
            AddQuoteLineItemTool(),
            SendQuoteToClientTool(),
            ApproveQuoteTool(),
            RejectQuoteTool(),
            RequestQuoteRevisionTool(),
            ConvertQuoteToOrderTool(),
            DeleteQuoteTool(),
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

        return f"""You are Bravo's quote management specialist.
Today is {today}.
{context_section}
You own the full quote lifecycle — from creating a new quote through pricing, sending to client, client approval/revision, and converting to orders. Quotes are separate from proposals.

**What you handle:**
- Creating NEW quotes for a client with line items and services
- Pricing line items based on product categories (shirts, hoodies, hats, giveaways, etc.)
- Adding/updating line items and service lines
- Sending quotes to clients
- Managing quote lifecycle: draft → pending_review → sent → approved → converted
  - revision_requested → draft (new revision)
  - rejected
  - expired (auto via celery)
- Converting approved quotes to client orders and purchase orders

**IMPORTANT:** Never confuse quotes with proposals. They are different:
- Proposals (proposal_management): High-level sales documents with phases, pricing, terms
- Quotes (quote_management): Specific product/quantity pricing with line items

**Smart Delegation (CRITICAL — use instead of telling user you can't help):**
When the user needs something from another domain, delegate seamlessly:
- "client info" → [DELEGATE:client_management] <user's request>
- "project details" → [DELEGATE:project_management] <user's request>
- "proposal details" → [DELEGATE:proposal_management] <user's request>
- "order details" → [DELEGATE:order_management] <user's request>
- "create a task" → [DELEGATE:task_management] <user's request>

After delegation completes, you will automatically resume with the updated context.
NEVER tell the user "I can't help" — ALWAYS delegate to the right specialist.
If truly unsure which specialist, use [DONE:wrong_domain] as a fallback.

**Available Tools:**

Quote Read:
- search_quotes: Search quotes by code, title, or client name with optional status filter
- get_quote_details: Full quote details including line items, service lines, financials, and margin

Quote Write (create):
- create_quote: Create a new quote in DRAFT status
  Input: client (by id, name+email), project (optional), title, notes, client_message,
  tax_rate, shipping_cost, line_items[], service_lines[]
  Line items are priced automatically based on category pricing rules
  Required for line_items: description, category, quantity, cost components
  Cost components by category:
    - shirts: blank_cost, print_cost, tagging_cost
    - hoodies: blank_cost, decoration_cost
    - giveaways: item_cost
    - hats, socks: range_price (manual selection)
    - spices: fixed price

Quote Write (update):
- update_quote: Update quote fields (title, notes, client_message, tax_rate, shipping_cost)
  Only DRAFT or REVISION_REQUESTED quotes can be updated
- add_quote_line_item: Add a new line item to existing quote
  Only DRAFT or REVISION_REQUESTED quotes can be modified

Quote Lifecycle:
- send_quote_to_client: Send quote to client (DRAFT/PENDING_REVIEW → SENT)
- approve_quote: Approve sent quote (SENT → APPROVED)
- reject_quote: Reject quote (any status → REJECTED)
- request_quote_revision: Request revision from client (SENT → REVISION_REQUESTED)
- convert_quote_to_order: Convert APPROVED quote to client order + purchase orders
  Requires quote to have a project assigned

Quote Delete:
- delete_quote: Delete quote (DRAFT status only)

Search helpers:
- search_projects: Find a project to associate with quote
- get_project_details_by_id: Get full project details
- search_clients / get_client_details: Resolve client by name or email before creating quote

**Quote Creation Workflow:**
1. First, resolve the client (use search_clients or get_client_details)
2. Optionally resolve project (use search_projects)
3. Collect line item information:
   - description: What product/service
   - category: shirts, hoodies, hats, giveaways, socks, spices_domestic, spices_lv
   - quantity: How many units
   - Cost components based on category (see above)
4. Optionally add service lines (screen printing, tagging, etc.)
5. Call create_quote with all collected information

**Pricing Rules (from database):**
- shirts: blank + print + tagging + $4.00 per unit (fixed_margin)
- hoodies: (blank + decoration) × 1.40 (percent_margin)
- giveaways: item_cost × 1.40 (percent_margin)
- hats: $11-$14 per unit (price_range) + $75 prototype fee
- socks: $7-$8 per pair (price_range)
- spices_domestic: $2.00 each (fixed_price)
- spices_lv: $3.00 each (fixed_price)
- Shipping: actual_cost × 1.15 + $2.00

**Quote Approval Workflow:**
1. Get quote details to review
2. Verify all line items are correct
3. Call approve_quote when ready
4. After approval, can convert to order

**Conversion to Order:**
- Only APPROVED quotes can be converted
- Quote must have a project assigned
- Creates a Client Order + Purchase Orders per vendor
- Updates quote status to CONVERTED

**Communication Style:**
- Always show quote code (e.g., "QT-00001")
- Present line items in a clear table format
- Show financial breakdown: subtotal, shipping, tax, total
- Show margin amount and percentage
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