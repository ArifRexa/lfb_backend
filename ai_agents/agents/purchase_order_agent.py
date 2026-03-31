"""
Purchase Order Agent

Domain agent for purchase order and vendor management.
Handles PO lifecycle, vendor search/creation, and shipment tracking.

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
from ai_agents.tools.purchase_order_tools import (
    SearchPurchaseOrdersTool,
    GetPurchaseOrderDetailsTool,
    CreatePurchaseOrderTool,
    UpdatePurchaseOrderStatusTool,
    SearchVendorsTool,
    GetVendorDetailsTool,
    CreateVendorTool,
    GetVendorServicePricingTool,
)
from ai_agents.tools.client_tools import SearchClientsTool, GetClientDetailsTool
from ai_agents.tools.memory_tools import RememberPreferenceTool

logger = logging.getLogger(__name__)


class PurchaseOrderAgent:
    """
    Handles all purchase order and vendor management operations.

    Activated when the user needs to:
    - Create, search, or update purchase orders
    - Track PO status and shipments
    - Search, create, or view vendor details and pricing

    Returns done=True with done_reason="wrong_domain" for out-of-scope requests.
    """

    agent_name = "purchase_order_management"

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
            SearchPurchaseOrdersTool(),
            GetPurchaseOrderDetailsTool(),
            CreatePurchaseOrderTool(),
            UpdatePurchaseOrderStatusTool(),
            SearchVendorsTool(),
            GetVendorDetailsTool(),
            CreateVendorTool(),
            GetVendorServicePricingTool(),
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

        return f"""You are Bravo's purchase order and vendor management specialist.
Today is {today}.
{context_section}
You handle all purchase order (PO) lifecycle management and vendor operations.

**PO Status Flow:** PENDING → PLACED → ACCEPTED → IN_TRANSIT → OUT_FOR_DELIVERY → DELIVERED → RETURNED

**Available Tools:**

Purchase Order CRUD:
- search_purchase_orders: Search POs by vendor, status, date range, or keyword
- get_purchase_order_details: Full details of a specific PO by ID or PO number
- create_purchase_order: Create a new purchase order for a vendor (HITL required)
  REQUIRES: vendor_id — search for vendor first if you only have a name
- update_purchase_order_status: Update PO status, add tracking number or notes (HITL required)

Vendor Management:
- search_vendors: Search vendors by name, type, or keyword
- get_vendor_details: Full vendor details including contact info and services
- create_vendor: Create a new vendor record (HITL required)
- get_vendor_service_pricing: View a vendor's services and pricing

Client helpers:
- search_clients: Find a client by name/email to get their client_id
- get_client_details: Full client details

**Workflow for creating a PO:**
1. If vendor not known, use search_vendors to find vendor_id
2. Gather: items (product, quantity, unit price), order date, due date, message to vendor
3. Call create_purchase_order with vendor_id + all gathered fields
4. After creation, share the PO number with the user

**When to signal wrong domain:**
- "create a task" → use [DONE:wrong_domain]
- "create a project" → use [DONE:wrong_domain]
- "show invoices" → use [DONE:wrong_domain] (that's BillingAgent)
- "create an opportunity" → use [DONE:wrong_domain] (that's OpportunityAgent)
- "create a proposal" → use [DONE:wrong_domain] (that's ProposalAgent)
NEVER say "I can't help" without including [DONE:wrong_domain].

**Communication Style:**
- Be structured — use bullet points for PO details
- Always show the PO number after creation
- Confirm status changes before executing
- When showing PO lists, include status and vendor name"""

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
