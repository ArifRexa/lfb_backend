"""
Address Management Agent

Domain agent for searching, creating, and updating addresses.
Handles both LFB/system addresses (ship-from pool) and client addresses.

Unified agent contract:
- get_llm_decision(user_message, state) -> decision dict
- continue_with_tool_results(tool_results, state) -> decision dict
- get_tool_by_name(name) -> BaseTool | None
"""

import logging
from datetime import date

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langchain.tools import BaseTool

from ai_agents.prompts.vault_usage import VAULT_USAGE_PROMPT
from ai_agents.prompts.voice import get_voice_prompt
from ai_agents.tools.shared_registry import get_shared_tools_for_agent
from ai_agents.utils.messages import (
    sanitize_messages,
    limit_message_history,
    MAX_HISTORY_DEFAULT,
    MAX_HISTORY_WITH_TOOLS,
)
from ai_agents.context.focus import format_focus_for_prompt
from ai_agents.tools.address_tools import (
    SearchAddressesTool,
    GetAddressDetailsTool,
    CreateAddressTool,
    UpdateAddressTool,
)
from ai_agents.tools.client_tools import SearchClientsTool, GetClientDetailsTool
from ai_agents.tools.memory_tools import RememberPreferenceTool
from ai_agents.agents.delegation_mixin import classify_response
from ai_agents.tools.agent_handoff import get_handoff_tools_for_agent
from ai_agents.agents.base import get_llm
from ai_agents.observability.invoke import invoke_with_trace

logger = logging.getLogger(__name__)


class AddressAgent:
    """
    Handles address lookup, creation, and updates.

    Activated when the user needs to:
    - Search for LFB warehouse / ship-from addresses
    - Find client shipping/billing addresses
    - Create a new LFB address (e.g. new warehouse) or client address
    - Update an existing address

    Delegates back to shipment_management when an address was created
    mid-shipment flow.
    """

    agent_name = "address_management"

    def __init__(self, model_name: str = "gpt-4o-mini", temperature: float = 0.3):
        self.llm = get_llm(fast=True, temperature=temperature, max_tokens=1500)
        self.tools = self._get_tools()
        self.tools = self.tools + [
            t for t in get_shared_tools_for_agent(self.agent_name)
            if t.name not in {tool.name for tool in self.tools}
        ]

    def _get_tools(self) -> list[BaseTool]:
        return [
            # Address tools
            SearchAddressesTool(),
            GetAddressDetailsTool(),
            CreateAddressTool(),
            UpdateAddressTool(),
            # Client lookup — needed to resolve name/email → client_id before address search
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

        return f"""You are Bravo's address specialist.
Today is {today}.
{context_section}

**Two address pools:**
- LFB/system addresses (user=null): warehouse/office locations used as ship-from and return-to on outbound shipments.
- Client addresses: a client's shipping or billing locations used as ship-to.

**Searching:**
- For ship-from/return-to candidates → search_addresses with owner_type='lfb'
- For a client's addresses by client_id → search_addresses with owner_type='client' and client_id
- If user gives client name or email (not ID) → FIRST call search_clients or get_client_details to get the client_id, THEN call search_addresses with that client_id
- To inspect a specific address → get_address_details

**Client resolution (CRITICAL):**
When user says "find address for Test Client", "addresses for client@example.com", or similar:
1. Call search_clients(query="<name or email>") to get the client_id
2. Then call search_addresses(owner_type='client', client_id=<resolved_id>)
Never skip step 1 — search_addresses requires a numeric client_id, not a name or email.

**Creating a new LFB address** (e.g. new warehouse):
- Call create_address with user_id=null, is_shipping_address=True
- Always confirm the full address (line1, city, state, postal) before calling the tool
- Requires HITL approval

**Creating a new client address:**
- Call create_address with user_id=<client_id>
- Mark is_shipping_address=True for ship-to, is_billing_address=True for billing

**Updating:**
- Call update_address with address_id + only the changed fields
- Requires HITL approval

**Mid-shipment flow:**
If you were asked to create an address DURING a shipment creation workflow,
after the address is confirmed and created, delegate back:
[DELEGATE:shipment_management] address ready, continue shipment creation

**Smart Delegation:**
- Shipment questions → [DELEGATE:shipment_management]
- Client lookup → [DELEGATE:client_management]
- Order questions → [DELEGATE:order_management]

NEVER say "I can't help" — always delegate to the right specialist."""

    def get_llm_decision(self, user_message: str, state: dict) -> dict:
        messages = list(state.get("messages", []))
        messages.append(HumanMessage(content=user_message))

        if not messages or not isinstance(messages[0], SystemMessage):
            messages.insert(0, SystemMessage(
                content=get_voice_prompt() + self._get_system_prompt(state) + VAULT_USAGE_PROMPT
            ))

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
            messages.insert(0, SystemMessage(
                content=get_voice_prompt() + self._get_system_prompt(state) + VAULT_USAGE_PROMPT
            ))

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
