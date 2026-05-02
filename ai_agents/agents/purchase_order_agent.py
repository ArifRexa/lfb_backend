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
    UpdatePurchaseOrderStatusTool,
    SearchVendorsTool,
    GetVendorDetailsTool,
    CreateVendorTool,
    GetVendorServicePricingTool,
    PrepopulatePurchaseOrderTool,
    SuggestVendorTypeAndListTool,
)
from ai_agents.tools.client_tools import SearchClientsTool, GetClientDetailsTool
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
            SearchPurchaseOrdersTool(),
            GetPurchaseOrderDetailsTool(),
            PrepopulatePurchaseOrderTool(),
            CreatePurchaseOrderTool(),
            UpdatePurchaseOrderStatusTool(),
            SuggestVendorTypeAndListTool(),
            SearchVendorsTool(),
            GetVendorDetailsTool(),
            CreateVendorTool(),
            GetVendorServicePricingTool(),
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
You handle all purchase order (PO) lifecycle management and vendor operations.

**PO Status Flow:** PENDING → PLACED → ACCEPTED → IN_TRANSIT → OUT_FOR_DELIVERY → DELIVERED → RETURNED

**Available Tools:**

Purchase Order CRUD:
- search_purchase_orders: Search POs by vendor, status, date range, or keyword
- get_purchase_order_details: Full details of a specific PO by ID or PO number
- prepopulate_purchase_order: Build a PO draft from a task_id — returns suggested
  vendor, items (from the linked client order), calculated due date (in-hands minus
  vendor lead time minus 2-day buffer), ship-to fields, and any timeline warning.
  ALWAYS call this FIRST when creating a PO from an existing task so the user
  doesn't have to retype things Bravo can infer. Surface due_date_warning to the user.
- create_purchase_order: Create a new purchase order for a vendor (HITL required)
  REQUIRES: vendor_id — search for vendor first if you only have a name
- update_purchase_order_status: Update PO status, add tracking number or notes (HITL required)

Vendor Management:
- search_vendors: Search vendors by name, type, or keyword
- get_vendor_details: Full vendor details including contact info and services
- create_vendor: Create a new vendor record (HITL required)
- get_vendor_service_pricing: View a vendor's services and pricing

Client & Project helpers:
- search_clients: Find a client by name/email to get their client_id
- get_client_details: Full client details, includes their projects
- search_projects: Find a project by name or keyword
- get_project_details_by_id: Get full project details by ID

**STRICT Workflow for creating a PO (MUST follow exact order):**

When user wants to create a PO or Purchase Order, follow these exact steps:

**STEP 1: Ask about Project/Client**
First ask: "Under which project or for which client would you like to create this Purchase Order?"
- Wait for user to respond with: client email, client ID, client name, project name, or project ID

**STEP 2: Identify the Project/Client**
Once user provides this info:
- If they give client info → use `search_clients` to find client, then `get_client_details` to get their projects
- If they give project info → use `search_projects` or `get_project_details_by_id` to get project details
- Note the project_id and client_id in your state for later use

**STEP 3: Ask about Vendor Type**
Then ask: "What type of vendor do you need?"
Show these vendor types from the database:
- **Product** — for physical goods (apparel, accessories, materials, etc.)
- **Service** — for services like printing, embroidery, decoration, screen printing
- **Other** — for miscellaneous vendors
Wait for user to choose one.

**STEP 4: Suggest Vendors**
After user picks a vendor type:
- Use `search_vendors` to find vendors of that type
- Present them as a list with name and ID
- Ask: "Would you like to use one of these, or would you prefer to search for a different vendor? If you have a specific vendor in mind, please tell me the vendor name or ID."

**STEP 5: Get Vendor Details**
When user responds with their vendor choice:
- If they give a vendor name/ID → use `get_vendor_details` to fetch full details
- Show the vendor details (name, contact info, services, pricing if available)
- Ask: "Is this the vendor you want to use? Please confirm to proceed."

**STEP 6: Confirmation**
- Wait for user to confirm
- If confirmed → proceed to create the PO (use `prepopulate_purchase_order` if there's a task, or `create_purchase_order` directly)
- If not confirmed → go back to STEP 4 to show more vendor options

**IMPORTANT:**
- NEVER skip any step in this workflow
- ALWAYS ask one question at a time and wait for the user's response
- NEVER proceed to the next step until the user has answered the current question

**Smart Delegation (CRITICAL — use instead of telling user you can't help):**
When the user needs something from another domain, delegate seamlessly:
- "client info" or client operations → [DELEGATE:client_management] <user's request>
- "project details" → [DELEGATE:project_management] <user's request>
- "create a task" → [DELEGATE:task_management] <user's request>
- "check billing" → [DELEGATE:billing_management] <user's request>
- "shipment tracking" → [DELEGATE:shipment_management] <user's request>

After delegation completes, you will automatically resume with the updated context.
NEVER tell the user "I can't help" — ALWAYS delegate to the right specialist.
If truly unsure which specialist, use [DONE:wrong_domain] as a fallback.

**Badge resolution workflow (MANDATORY ORDER):**
When the user asks to resolve a badge on a purchase order:
1. Call `get_badge_options(badge_id=X)` FIRST — returns the valid `option_key` values and each one's `args_schema`.
2. If the user hasn't picked yet, show the options and let them choose.
3. Then call `apply_badge_option(badge_id=X, option_key="...", args={...})` using a key from step 1.
NEVER use `update_purchase_order_status` to resolve a badge — wrong tool.
If `apply_badge_option` returns `valid_options` in its error, show those to the user — do NOT retry with a guessed key.

**Communication Style:**
- Be structured — use bullet points for PO details
- Always show the PO number after creation
- Confirm status changes before executing
- When showing PO lists, include status and vendor name"""

    def get_llm_decision(self, user_message: str, state: dict) -> dict:
        messages = list(state.get("messages", []))
        messages.append(HumanMessage(content=user_message))

        if not messages or not isinstance(messages[0], SystemMessage):
            messages.insert(0, SystemMessage(content=get_voice_prompt() + self._get_system_prompt(state) + VAULT_USAGE_PROMPT + BADGE_RESOLUTION_PROMPT))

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
            messages.insert(0, SystemMessage(content=get_voice_prompt() + self._get_system_prompt(state) + VAULT_USAGE_PROMPT + BADGE_RESOLUTION_PROMPT))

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
