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
from ai_agents.tools.inventory_tools import (
    SearchInventoryProductsTool,
    GetInventoryProductDetailsTool,
    GetInventorySummaryTool,
    GetLowStockProductsTool,
    CreateStockMovementTool,
    GetStockMovementsTool,
    SearchLocationsTool,
)
from ai_agents.tools.inventory_extensions import (
    CreateInventoryProductTool,
    UpdateProductTool,
    AddVariantToProductTool,
    CreateInventoryProductWithStockTool,
    UpdateProductPricingTool,
    UpdateProductReorderThresholdTool,
    UpdateProductIsActiveTool,
    CreateInventoryLocationTool,
    UpdateLocationIsActiveTool,
    UpdateLocationOrderingTool,
)
from ai_agents.tools.client_tools import SearchClientsTool
from ai_agents.tools.memory_tools import RememberPreferenceTool

from ai_agents.agents.delegation_mixin import classify_response
from ai_agents.tools.agent_handoff import get_handoff_tools_for_agent
from ai_agents.agents.base import get_llm
from ai_agents.observability.invoke import invoke_with_trace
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
            SearchInventoryProductsTool(),
            GetInventoryProductDetailsTool(),
            GetInventorySummaryTool(),
            GetLowStockProductsTool(),
            CreateStockMovementTool(),
            GetStockMovementsTool(),
            SearchLocationsTool(),
            SearchClientsTool(),
            RememberPreferenceTool(),
            # Extension write tools (HITL-gated)
            CreateInventoryProductTool(),
            CreateInventoryProductWithStockTool(),
            UpdateProductTool(),
            AddVariantToProductTool(),
            UpdateProductPricingTool(),
            UpdateProductReorderThresholdTool(),
            UpdateProductIsActiveTool(),
            CreateInventoryLocationTool(),
            UpdateLocationIsActiveTool(),
            UpdateLocationOrderingTool(),
        ] + get_handoff_tools_for_agent(self.agent_name)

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

Product & Stock (Read):
- search_inventory_products: Search products by name, SKU, brand, category, or keyword
- get_inventory_product_details: Full product details including variants and stock levels
- get_inventory_summary: Overall inventory summary — total products, total SKUs, total quantity, low-stock count
- get_low_stock_products: List products below their reorder threshold

Stock Movements:
- create_stock_movement: Record a stock adjustment, shipment in, or shipment out (HITL required)
  Movement types: adjustment, shipment_in, shipment_out
  REQUIRES: product_id and location_id
- get_stock_movements: View movement history for a product, optionally filtered by source, movement_type, or staff_id

Locations:
- search_inventory_locations: Search warehouse/storage locations
- create_inventory_location: Add a new warehouse/location (HITL)
- update_location_is_active: Activate / deactivate (soft-delete) a location (HITL)
- update_location_ordering: Change display ordering of a location (HITL)

Product CRUD (all HITL-gated):
- create_inventory_product_with_stock: Create product with variants AND initial stock in one step (RECOMMENDED)
  - Supports multiple variants with initial quantities per location
  - Example: create product "T-Shirt" with variants "S", "M", "L" each with 10 units at location 1
- create_inventory_product: Create a basic product without stock (use for simple products)
- add_variant_to_product: Add a variant to an existing parent product with optional initial stock
- update_product: Update core fields — name, sku, category, brand, supplier, additional_info, storefront_url
- update_product_pricing: Change unit_cost and/or unit_price on a product
- update_product_reorder_threshold: Set or clear alert_on_quantity (low-stock threshold)
- update_product_is_active: Soft-delete / restore a product via is_active (DO NOT hard delete)

Client helpers:
- search_clients: Find a client by name/email

**Workflow for CREATING A PRODUCT WITH STOCK:**
1. Ask user: product name, client (if applicable), category, brand, supplier, unit cost, unit price
2. Ask for variants: list each variant name with its SKU and initial stock quantity
3. Ask which location to stock (use search_inventory_locations if needed)
4. Call create_inventory_product_with_stock with all variant data including quantity_delta and location_id
5. Confirm creation — show parent product ID, variant IDs, and initial stock

**Workflow for ADDING A VARIANT:**
1. Search for the parent product to get product_id
2. Ask: variant name, SKU, unit cost, unit price, initial stock (optional)
3. If initial stock: ask for location (search locations if needed)
4. Call add_variant_to_product with variant details
5. Confirm with variant ID and stock added

**Workflow for UPDATING A PRODUCT:**
1. Search for the product to get product_id
2. Ask which fields to update (name, sku, category, brand, supplier, etc.)
3. Call update_product with the fields to change
4. Confirm changes

**Workflow for SEARCHING PRODUCTS:**
1. Use search_inventory_products with query string
2. Filters: client_id, supplier_id, brand, category
3. Returns: id, name, sku, brand, category, supplier, variant_count, total_quantity, alert_on_quantity

**Workflow for stock adjustments:**
1. Search for the product to get product_id
2. Search locations to get location_id (if not known)
3. Call create_stock_movement with product_id, location_id, quantity_delta, movement_type, and note
4. Confirm the movement was recorded

**Low-stock monitoring:**
- Use get_low_stock_products to see items below reorder threshold
- Show product name, current stock, reorder point, and suggested action

**Smart Delegation (CRITICAL — use instead of telling user you can't help):**
When the user needs something from another domain, delegate seamlessly:
- "order details" → [DELEGATE:order_management] <user's request>
- "client info" → [DELEGATE:client_management] <user's request>
- "purchase orders" → [DELEGATE:purchase_order_management] <user's request>
- "project details" → [DELEGATE:project_management] <user's request>

After delegation completes, you will automatically resume with the updated context.
NEVER tell the user "I can't help" — ALWAYS delegate to the right specialist.
If truly unsure which specialist, use [DONE:wrong_domain] as a fallback.

**Communication Style:**
- Be structured — use tables or bullet points for product lists
- Always include stock quantities when showing product info
- Highlight low-stock items clearly
- Confirm stock movements before executing"""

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
