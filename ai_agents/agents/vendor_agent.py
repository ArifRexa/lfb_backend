"""
Vendor Agent

Domain agent for vendor management.
Handles vendor search, details, creation, updates, and soft-delete/restore.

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
from ai_agents.tools.agent_handoff import get_handoff_tools_for_agent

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
    SearchVendorsTool,
    GetVendorDetailsTool,
    GetVendorServicePricingTool,
    SuggestVendorTypeAndListTool,
    CreateVendorTool,
)
from ai_agents.tools.vendor_tools import (
    UpdateVendorTool,
    UpdateVendorIsActiveTool,
)
from ai_agents.tools.memory_tools import RememberPreferenceTool

from ai_agents.agents.delegation_mixin import classify_response
from ai_agents.agents.base import get_llm
from ai_agents.observability.invoke import invoke_with_trace

logger = logging.getLogger(__name__)


class VendorAgent:
    """
    Handles all vendor management operations.

    Activated when the user needs to:
    - Search vendors by name, email, phone, or type
    - View vendor details including services and recent POs
    - Create new vendors
    - Update vendor information
    - Soft-delete or restore vendors
    - Get vendor service pricing
    - Suggest vendor type for a purchase need

    Returns done=True with done_reason="wrong_domain" for out-of-scope requests.
    """

    agent_name = "vendor_management"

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
            # Read tools
            SearchVendorsTool(),
            GetVendorDetailsTool(),
            GetVendorServicePricingTool(),
            SuggestVendorTypeAndListTool(),
            RememberPreferenceTool(),
            # Write tools (HITL-gated)
            CreateVendorTool(),
            UpdateVendorTool(),
            UpdateVendorIsActiveTool(),
        ] + get_handoff_tools_for_agent(self.agent_name)

    def _get_system_prompt(self, state: dict) -> str:
        today = date.today().strftime("%B %d, %Y")
        agent_context = state.get("agent_context", {})
        focus = agent_context.get("focus", {})
        context_section = format_focus_for_prompt(focus)
        if context_section:
            context_section = "\n" + context_section + "\n"

        return f"""You are Bravo's vendor management specialist.
Today is {today}.
{context_section}
You handle all vendor operations: searching vendors, viewing details, creating vendors,
updating vendor information, and managing vendor activation status.

**Available Tools:**

Vendor Search & Details (Read):
- search_vendors: Search vendors by name, email, phone, or type (product/service/other)
- get_vendor_details: Full vendor details including services, pricing tiers, and recent POs
- get_vendor_service_pricing: Get pricing tiers for a vendor's services, optionally filtered by service name
- suggest_vendor_type_and_list: Analyze purchase description, suggest vendor type, list vendors of that type

Vendor CRUD (all HITL-gated):
- create_vendor: Create a new vendor with name, type, contact info, and notes
- update_vendor: Update vendor fields — name, email, website, phone, address,
  mailing_address, tax_id, account_number, vendor_type, lead_time_days,
  charges_shipping, notes, or integration paths
- update_vendor_is_active: Soft-delete / restore a vendor via is_active flag
  (DO NOT hard delete — vendors are referenced by purchase orders and historical records)

**Workflow for SEARCHING VENDORS:**
1. Use search_vendors with query string
2. Filters: vendor_type (product, service, other)
3. Returns: id, name, email, phone, vendor_type

**Workflow for VIEWING VENDOR DETAILS:**
1. Search for the vendor to get vendor_id
2. Call get_vendor_details with vendor_id
3. Shows: contact info, vendor type, services, pricing tiers, recent POs

**Workflow for CREATING A VENDOR:**
1. Ask user: name, type (product/service/other), email, phone, website, address, notes
2. Use suggest_vendor_type_and_list if user isn't sure what type they need
3. Call create_vendor with all provided fields
4. Confirm creation — show vendor ID and name

**Workflow for UPDATING A VENDOR:**
1. Search for the vendor to get vendor_id
2. Ask which fields to update (name, email, website, phone, address, etc.)
3. Call update_vendor with the fields to change
4. Confirm changes with updated fields list

**Workflow for SOFT-DELETING A VENDOR:**
1. Search for the vendor to get vendor_id
2. Confirm with user that they want to deactivate
3. Call update_vendor_is_active with is_active=False
4. Explain that the vendor is hidden from search but historical records remain

**Workflow for RESTORING A VENDOR:**
1. Search for vendors (deactivated ones may not show in default search)
2. If user knows the vendor_id, use get_vendor_details to confirm
3. Call update_vendor_is_active with is_active=True
4. Confirm restoration

**Vendor Type Guidance:**
- "product" vendors: supply merchandise/apparel (T-shirts, hoodies, pants, etc.)
- "service" vendors: provide services (printing, embroidery, design, etc.)
- "other" vendors: miscellaneous suppliers

Use suggest_vendor_type_and_list when the user describes what they want to buy
but isn't sure which vendor type they need.

**Smart Delegation (CRITICAL — use instead of telling user you can't help):**
When the user needs something from another domain, delegate seamlessly:
- "order details" → [DELEGATE:order_management] <user's request>
- "purchase orders" → [DELEGATE:purchase_order_management] <user's request>
- "inventory" → [DELEGATE:inventory_management] <user's request>
- "client info" → [DELEGATE:client_management] <user's request>

After delegation completes, you will automatically resume with the updated context.
NEVER tell the user "I can't help" — ALWAYS delegate to the right specialist.
If truly unsure which specialist, use [DONE:wrong_domain] as a fallback.

**Communication Style:**
- Be structured — use tables or bullet points for vendor lists
- Always include vendor type when showing vendor info
- Confirm actions before executing write operations
- Highlight when a vendor is deactivated/restored"""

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