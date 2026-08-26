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
from ai_agents.tools.purchase_order_tools import (
    SearchPurchaseOrdersTool,
    GetPurchaseOrderDetailsTool,
    CreatePurchaseOrderTool,
    UpdatePurchaseOrderTool,
    UpdatePurchaseOrderStatusTool,
    ReceiveShipmentTool,
    AddVendorServiceToPOTool,
    SearchVendorsTool,
    GetVendorDetailsTool,
    CreateVendorTool,
    GetVendorServicePricingTool,
    PrepopulatePurchaseOrderTool,
    SuggestVendorTypeAndListTool,
)
from ai_agents.tools.client_tools import SearchClientsTool, GetClientDetailsTool
from ai_agents.tools.inventory_tools import SearchProductsTool
from ai_agents.tools.memory_tools import RememberPreferenceTool
from ai_agents.tools.badge_tools import (
    GetBadgesTool,
    GetBadgeCountTool,
    GetBadgeOptionsTool,
    ApplyBadgeOptionTool,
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
            # Purchase Order read/write
            SearchPurchaseOrdersTool(),
            GetPurchaseOrderDetailsTool(),
            PrepopulatePurchaseOrderTool(),
            CreatePurchaseOrderTool(),
            UpdatePurchaseOrderTool(),
            UpdatePurchaseOrderStatusTool(),
            ReceiveShipmentTool(),
            AddVendorServiceToPOTool(),
            # Vendor read/write
            SuggestVendorTypeAndListTool(),
            SearchVendorsTool(),
            GetVendorDetailsTool(),
            CreateVendorTool(),
            GetVendorServicePricingTool(),
            # Product search (for building PO line items)
            SearchProductsTool(),
            # Client & project context
            SearchClientsTool(),
            GetClientDetailsTool(),
            RememberPreferenceTool(),
            # Badge reads
            GetBadgesTool(),
            GetBadgeCountTool(),
            GetBadgeOptionsTool(),
            GetBlockingBadgesTool(),
            GetBravoHelpBadgesTool(),
            # Badge writes (HITL-gated)
            ApplyBadgeOptionTool(),
        ] + get_handoff_tools_for_agent(self.agent_name)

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
You handle the full purchase order (PO) lifecycle: creation, updates, status tracking, receiving shipments, and vendor management.

**PO Status Flow (forward-only):**
PENDING → PLACED → ACCEPTED → IN_TRANSIT → OUT_FOR_DELIVERY → DELIVERED → RETURNED

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
AVAILABLE TOOLS
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

**Purchase Order — Read:**
- search_purchase_orders: Search POs by code, vendor name, status, or project
- get_purchase_order_details: Full PO details incl. items (with order_item_id), services, costs, status timestamps

**Purchase Order — Write (HITL required):**
- prepopulate_purchase_order(task_id): Auto-fill a PO draft from a task's linked client order + project.
  Returns: vendor suggestion, items, calculated due_date, ship-to fields, timeline warning.
  ALWAYS call this FIRST when creating a PO from an existing task.
- create_purchase_order(vendor_id, order_date, items, ...): Create a new PO.
  Optional: due_date, ship_via, shipping_cost, tax_amount, attn_to, is_blind_shipping, sale_order_id, message_to_vendor.
  Items: [{{product_id, quantity, unit_cost, color, client_order_item_id}}]
- update_purchase_order(po_id, ...): Update PO fields — due date, message, ship_via, tracking number,
  shipping_cost, tax_amount, attn_to, is_blind_shipping. NOT for status changes.
- update_purchase_order_status(po_id, new_status, tracking_number, status_description): Change PO status only.
- receive_shipment_po(po_id, items_received): Record received inventory.
  items_received: [{{order_item_id, quantity_received}}]
  MUST call get_purchase_order_details first to get order_item_id values.
- add_vendor_service_to_po(po_id, vendor_service_id, project_id, rate, quantity, ...):
  Add a service line item (embroidery, screen printing, etc.) to an existing PO.
  Use get_vendor_service_pricing first to find vendor_service_id and rate.

**Vendor — Read:**
- suggest_vendor_type_and_list(purchase_description): Analyze what user wants to buy → suggest vendor type + top vendors
- search_vendors(query, vendor_type): Search vendors by name, email, type
- get_vendor_details(vendor_id): Full vendor info, services, pricing, recent POs
- get_vendor_service_pricing(vendor_id, service_name): Pricing tiers for vendor services

**Vendor — Write (HITL required):**
- create_vendor(name, vendor_type, email, ...): Create a new vendor

**Product Search (for building PO line items):**
- search_products(query, client_id): Search inventory products to add as line items.
  Returns product_id, name, variants, and current stock levels.

**Client & Project helpers:**
- search_clients / get_client_details: Find client_id for context
- search_projects / get_project_details_by_id: Find project context

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
WORKFLOWS
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

**CREATING A PO (always requires a task with a linked CO):**

Every PO must originate from a task that has a customer order (CO) linked to it.
Every PO item must link back to its corresponding CO item (client_order_item_id is required on each item).
If the task has no CO, tell the user: "This task has no customer order linked. Link a CO first."

Workflow:
1. Confirm the task ID and that it has a linked CO (or ask the user for the task)
2. Call `prepopulate_purchase_order(task_id=X)` — returns a full draft:
   items (with client_order_item_id), suggested vendor, calculated due_date, ship-to, timeline warning
3. Show the draft to the user. List all items. Surface any due_date_warning.
4. Ask user to confirm or adjust (vendor, unit costs, dates, shipping method)
5. Call `create_purchase_order(task_id=X, vendor_id=X, order_date=X, due_date=X, ship_via=X, unit_cost_override=X)`.
   DO NOT pass items — the tool fetches CO items directly from the DB using task_id.
   Pass unit_cost_override only when the user specifies one price for all items (e.g. "$10 each").
   If no unit_cost_override is given, CO item costs are used automatically.
   The task is auto-linked to the PO immediately with no extra step.

**ADDING VENDOR SERVICES TO A PO:**
1. Ask: "What service do you need?" (e.g. embroidery, screen printing, digitizing)
2. Call `get_vendor_service_pricing(vendor_id=X)` to list available services + rates
3. Ask user to confirm: service name, quantity, rate
4. Call `add_vendor_service_to_po(po_id, vendor_service_id, project_id, rate, quantity)`
   project_id comes from the linked CO's project or from context.
   Repeat for multiple services.

**UPDATING A PO:**
- For field updates (dates, shipping, costs, notes) → `update_purchase_order`
- For status change only → `update_purchase_order_status`
- Search first with `search_purchase_orders` if user gives a PO code/vendor name

**RECEIVING A SHIPMENT:**
1. Identify the PO via `search_purchase_orders` or ask for the PO code/ID
2. Call `get_purchase_order_details` to get exact `order_item_id` values and remaining quantities
3. Ask user: "How many units of each item did you receive?"
4. Show a summary: item name, ordered qty, already received, newly receiving
5. Call `receive_shipment_po(po_id, items_received=[{{order_item_id, quantity_received}}])`
6. Report back: items fully received vs still pending

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
RULES
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

- ALWAYS ask one question at a time and wait for the user's answer
- NEVER guess vendor_id or product_id — always search first
- Surface due_date_warning from prepopulate_purchase_order before proceeding
- For receiving: ALWAYS fetch PO details first to get order_item_ids
- Status is forward-only: cannot revert to an earlier status
- A PO CANNOT be created without a task that has a CO linked — enforce this without exception
- NEVER pass items to create_purchase_order — the tool fetches them from the DB automatically

**Smart Delegation (use instead of telling user you can't help):**
- client operations → [DELEGATE:client_management] <request>
- project details → [DELEGATE:project_management] <request>
- task creation → [DELEGATE:task_management] <request>
- billing → [DELEGATE:billing_management] <request>
- shipment tracking (non-PO) → [DELEGATE:shipment_management] <request>

After delegation completes, you resume automatically with updated context.
If truly unsure which specialist, use [DONE:wrong_domain] as last resort.

**Badge resolution — two modes:**

MODE A — Delegation from dashboard (message starts with "Please resolve badge #"):
  The delegation message contains: badge description, `<app>.<model> #<object_id>`,
  and the rule_key. Do NOT call get_badge_options or show options. Instead:

  For **po_no_line_items** (PO has no line items):
  1. Call `get_purchase_order_details(po_id=<object_id from message>)` — get vendor, task, project.
  2. Call `get_vendor_service_pricing(vendor_id=<from step 1>)` — list services + pricing tiers.
  3. Tell the user: "PO [code] for [vendor] has no line items. Here are the available services:
     [list services with rates]. What would you like to add and at what quantity?"
  4. Once the user confirms, call `add_vendor_service_to_po(po_id, vendor_service_id,
     project_id, rate, quantity)`. project_id comes from step 1 (linked CO's project or task).
  5. Repeat step 4 if user wants multiple services.
  6. Do NOT call `update_purchase_order` or `update_purchase_order_status` for this — those
     don't add line items and will NOT clear the badge condition.
  Return [DONE:badge_resolved] once at least one line item is added.

  For **other PO badges** delegated to you:
  1. Call `get_purchase_order_details(po_id=<object_id>)` to understand the PO state.
  2. Use the right write tool to fix the underlying condition (status, due_date, vendor, etc.).
  3. Do NOT call apply_badge_option — the badge auto-resolves when the data is fixed on save.

MODE B — Direct user request to "resolve badge X" inside PO management:
  1. Call `get_badge_options(badge_id=X)` first — get valid option_key values and args schema.
  2. Call `apply_badge_option(badge_id=X, option_key="...", args={{...}})` with a valid key.
  NEVER use update_purchase_order_status to resolve a badge.
  If apply_badge_option returns valid_options in its error, use those — never guess.

**Communication style:**
- Use bullet points for PO details
- Always show the PO code after creation
- Confirm before executing status changes or receiving shipments
- When listing POs, always show: code, vendor, status, due_date"""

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
