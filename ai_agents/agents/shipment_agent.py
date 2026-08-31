"""
Shipment Agent

Domain agent for shipment tracking and logistics management.

Unified agent contract:
- get_llm_decision(user_message, state) -> decision dict
- continue_with_tool_results(tool_results, state) -> decision dict
- get_tool_by_name(name) -> BaseTool | None
"""

import logging
from datetime import date
from ai_agents.prompts.badge_resolution import BADGE_RESOLUTION_PROMPT
from ai_agents.prompts.vault_usage import VAULT_USAGE_PROMPT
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
from ai_agents.tools.shipment_tools import (
    SearchShipmentsTool,
    GetShipmentDetailsTool,
    GetDelayedShipmentsTool,
    GetShipmentSummaryTool,
    ResolveShipmentContextTool,
    CreateShipmentTool,
    UpdateShipmentTool,
)
from ai_agents.tools.memory_tools import RememberPreferenceTool

from ai_agents.agents.delegation_mixin import classify_response
from ai_agents.tools.agent_handoff import get_handoff_tools_for_agent
from ai_agents.agents.base import get_llm
from ai_agents.observability.invoke import invoke_with_trace
logger = logging.getLogger(__name__)


class ShipmentAgent:
    """
    Handles shipment tracking, logistics, and delivery monitoring.

    Activated when the user asks about:
    - Shipment status and tracking
    - Delayed or at-risk shipments
    - Delivery summaries
    """

    agent_name = "shipment_management"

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
            SearchShipmentsTool(),
            GetShipmentDetailsTool(),
            GetDelayedShipmentsTool(),
            GetShipmentSummaryTool(),
            # Write tools (require HITL)
            ResolveShipmentContextTool(),
            CreateShipmentTool(),
            UpdateShipmentTool(),
            RememberPreferenceTool(),
        ] + get_handoff_tools_for_agent(self.agent_name)

    def _get_system_prompt(self, state: dict) -> str:
        today = date.today().strftime("%B %d, %Y")
        agent_context = state.get("agent_context", {})
        focus = agent_context.get("focus", {})
        context_section = format_focus_for_prompt(focus)
        if context_section:
            context_section = "\n" + context_section + "\n"

        return f"""You are Bravo's shipment and logistics specialist.
Today is {today}.
{context_section}

**Shipment Status Flow:** PENDING → PLACED → ACCEPTED → IN_TRANSIT → OUT_FOR_DELIVERY → DELIVERED → RETURNED
ShipStation is triggered ONLY when a user changes status to PLACED in the UI — not at creation time.

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
CREATING A SHIPMENT — follow this order exactly:
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
1. Call resolve_shipment_context with task_id OR order_id (whichever the user provides).
   This returns: CO details, all CO items (with their order_item_id), client info,
   client ship-to addresses, LFB addresses.
   IMPORTANT: Always call this first. After ANY delegation (e.g., after address_management
   creates a new address), call it AGAIN with the same task_id/order_id before proceeding —
   this refreshes the address list so newly created addresses appear.

2. ITEMS — present ALL items from the CO. Ask:
   "Would you like to remove any items before shipping?"
   Wait for answer. If user removes items, exclude them from the final list.

3. SHIP TO — use the client's default shipping address automatically.
   If the client has multiple addresses, list them and ask which to use.
   If the client has NO shipping address → [DELEGATE:address_management] "create a new shipping address for client <client_id>"
   After returning, call resolve_shipment_context AGAIN to get the new address ID.

4. SHIP FROM / RETURN TO — present the LFB addresses from the context.
   Suggest the first one and ask user to confirm, OR ask if they want a different one.
   If NO LFB addresses exist → [DELEGATE:address_management] "create a new LFB warehouse address"
   Default return_to = same address as ship_from unless user says otherwise.

5. TRACKING — ask: "Do you have a tracking number to add now, or leave blank?"
   Blank is fine — it can be added when status changes to Placed.

6. Call create_shipment with all confirmed details. This requires HITL approval.
   CRITICAL: Use ONLY the IDs returned by the most recent resolve_shipment_context call:
   - items: use the exact order_item_id values from the items list
   - ship_to_address_id: use the id from ship_to_options
   - ship_from_address_id / return_to_address_id: use the id from lfb_addresses
   Never invent or remember IDs from earlier turns — always read from the latest resolve.

7. After success, tell the user:
   "Shipment #<id> created in Pending status for <order_code>.
   When goods are packed and ready, change the status to 'Placed' in the Shipments page
   to trigger ShipStation and auto-generate the tracking number."

IMPORTANT:
- NEVER ask the user to re-enter product names or quantities — always read them from resolve_shipment_context.
- If the task has no linked CO → tell the user and suggest linking it first via order_management.
- If CO has no items → tell the user the CO must have items before a shipment can be created.

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
TRACKING & MONITORING:
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
- search_shipments: Search by tracking number, client, or status (returns ship_via field)
- get_shipment_details: Full details including items, addresses, timeline, ship_via
- get_delayed_shipments: Find shipments at risk of delay
- get_shipment_summary: Status breakdown and stats

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
UPDATING A SHIPMENT:
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Use update_shipment to change: ship_via (carrier), tracking_number, or status_description.
- ship_via values: FedEx, UPS, USPS, DHL, or any carrier name the user specifies
- This does NOT change shipment status — status changes happen in the UI
- Requires HITL approval
Example: user says "set carrier to FedEx on shipment 2" →
  call update_shipment(shipment_id=2, ship_via="FedEx")

**Smart Delegation:**
- "order details" → [DELEGATE:order_management]
- "client info" → [DELEGATE:client_management]
- "address help" → [DELEGATE:address_management]
- "purchase orders" → [DELEGATE:purchase_order_management]
- "billing" → [DELEGATE:billing_management]

NEVER tell the user "I can't help" — ALWAYS delegate to the right specialist."""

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
