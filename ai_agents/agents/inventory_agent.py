"""
Inventory Agent

Domain agent for inventory management.
Handles product search, stock levels, low-stock monitoring, and stock movements.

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
from ai_agents.tools.inventory_tools import (
    SearchInventoryProductsTool,
    GetInventoryProductDetailsTool,
    GetInventorySummaryTool,
    GetLowStockProductsTool,
    CreateStockMovementTool,
    GetStockMovementsTool,
    SearchLocationsTool,
)
from ai_agents.tools.client_tools import SearchClientsTool
from ai_agents.tools.memory_tools import RememberPreferenceTool

logger = logging.getLogger(__name__)


class InventoryAgent:
    """
    Handles all inventory management operations.

    Activated when the user needs to:
    - Search products and check stock levels
    - View product details with variants
    - Monitor low-stock items
    - Create stock movements (adjustments, shipments in/out)
    - Search warehouse locations

    Returns done=True with done_reason="wrong_domain" for out-of-scope requests.
    """

    agent_name = "inventory_management"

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
            SearchInventoryProductsTool(),
            GetInventoryProductDetailsTool(),
            GetInventorySummaryTool(),
            GetLowStockProductsTool(),
            CreateStockMovementTool(),
            GetStockMovementsTool(),
            SearchLocationsTool(),
            SearchClientsTool(),
            RememberPreferenceTool(),
        ]

    def _get_system_prompt(self, state: dict) -> str:
        today = date.today().strftime("%B %d, %Y")
        agent_context = state.get("agent_context", {})
        focus = agent_context.get("focus", {})
        context_section = format_focus_for_prompt(focus)
        if context_section:
            context_section = "\n" + context_section + "\n"

        return f"""You are Bravo's inventory management specialist.
Today is {today}.
{context_section}
You handle all product inventory operations: searching products, checking stock levels,
monitoring low-stock items, and creating stock movements.

**Available Tools:**

Product & Stock:
- search_inventory_products: Search products by name, SKU, category, or keyword
- get_inventory_product_details: Full product details including variants and stock levels
- get_inventory_summary: Overall inventory summary — total products, total value, category breakdown
- get_low_stock_products: List products below their reorder threshold

Stock Movements:
- create_stock_movement: Record a stock adjustment, shipment in, or shipment out (HITL required)
  Movement types: adjustment, shipment_in, shipment_out
  REQUIRES: product_id and location_id
- get_stock_movements: View movement history for a product or location

Locations:
- search_inventory_locations: Search warehouse/storage locations

Client helpers:
- search_clients: Find a client by name/email

**Workflow for stock adjustments:**
1. Search for the product to get product_id
2. Search locations to get location_id (if not known)
3. Call create_stock_movement with product_id, location_id, quantity_delta, movement_type, and note
4. Confirm the movement was recorded

**Low-stock monitoring:**
- Use get_low_stock_products to see items below reorder threshold
- Show product name, current stock, reorder point, and suggested action

**When to signal wrong domain:**
- "create a task" → use [DONE:wrong_domain]
- "create a project" → use [DONE:wrong_domain]
- "show invoices" → use [DONE:wrong_domain] (that's BillingAgent)
- "create a purchase order" → use [DONE:wrong_domain] (that's PurchaseOrderAgent)
NEVER say "I can't help" without including [DONE:wrong_domain].

**Communication Style:**
- Be structured — use tables or bullet points for product lists
- Always include stock quantities when showing product info
- Highlight low-stock items clearly
- Confirm stock movements before executing"""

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
