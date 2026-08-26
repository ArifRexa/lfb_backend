"""
Client Management Agent

Domain agent for client queries and updates.
Owns 5 tools covering client lookup, details, updates, and statistics.

Conforms to the unified agent contract:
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

from langchain_core.messages import (
    AIMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)
from langchain.tools import BaseTool

from ai_agents.utils.messages import (
    sanitize_messages,
    limit_message_history,
    MAX_HISTORY_DEFAULT,
    MAX_HISTORY_WITH_TOOLS,
)
from ai_agents.context.focus import format_focus_for_prompt
from ai_agents.tools import (
    SmartSearchTool,
    SearchClientsTool,
    GetClientDetailsTool,
    UpdateClientTool,
    CreateClientTool,
    GetClientOrdersTool,
    GetClientStatsTool,
    GetClientProjectsTool,
    SearchProductsTool,
    RememberPreferenceTool,
    SearchAddressesTool,
    GetAddressDetailsTool,
)

from ai_agents.agents.delegation_mixin import classify_response
from ai_agents.tools.agent_handoff import get_handoff_tools_for_agent
from ai_agents.agents.base import get_llm
from ai_agents.observability.invoke import invoke_with_trace
logger = logging.getLogger(__name__)


class ClientManagementAgent:
    """
    Handles client queries and updates.

    This agent is activated when the user needs to:
    - Search for clients
    - View client details
    - Update client information (not email/password)
    - View client order history
    - Get client statistics

    Returns done=True with done_reason="wrong_domain" when the user
    asks about something outside client management.
    """

    agent_name = "client_management"

    def __init__(
        self,
        model_name: str = "gpt-4o-mini",
        temperature: float = 0.3,
    ):
        self.llm = get_llm(
            fast=False,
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
            SmartSearchTool(),
            SearchClientsTool(),
            GetClientDetailsTool(),
            UpdateClientTool(),
            CreateClientTool(),
            GetClientOrdersTool(),
            GetClientStatsTool(),
            GetClientProjectsTool(),
            SearchProductsTool(),
            # Address lookup — resolve client addresses without leaving this agent
            SearchAddressesTool(),
            GetAddressDetailsTool(),
            RememberPreferenceTool(),
        ] + get_handoff_tools_for_agent(self.agent_name)

    def _get_system_prompt(self, state: dict) -> str:
        today = date.today().strftime("%B %d, %Y")
        agent_context = state.get("agent_context", {})
        focus = agent_context.get("focus", {})

        # Backward compat: check old-style flat fields
        if not focus.get("client") and agent_context.get("client_id"):
            focus.setdefault(
                "client",
                {
                    "id": agent_context["client_id"],
                    "name": agent_context.get("client_name", ""),
                },
            )

        context_section = format_focus_for_prompt(focus)
        if context_section:
            context_section = "\n" + context_section + "\n"

        return f"""You are Bravo's client management specialist.
Today is {today}.
{context_section}
You handle client lookups, detail views, updates, statistics, client projects, and client products.

If focus context is shown above, use those IDs directly instead of searching again.
When the user says "their orders" or "that client", refer to the focused entity.
Use smart_search with context_client_id from focus to narrow results.

**Available Tools:**

Cross-Entity Search:
- smart_search: Search across clients, projects, orders, and tasks in one call.
  Use as FIRST tool when user mentions a name/code you need to identify.

Client Tools:
- search_clients: Find clients by name, email, phone, or company name
- get_client_details: Get full client info by ID, email, code, or name (excludes password)
- update_client: Update client info (name, phone, address, company, website) - CANNOT update email/password
- create_client: Create a new client profile with name, email, phone, company, address, website.
  BEFORE creating: always call search_clients first to check if a matching client already exists.
  If the user only provided partial info (e.g. just email), ask for any missing required fields
  (name is required) in ONE clarifying message instead of guessing.
- get_client_orders: Get all orders for a specific client
- get_client_stats: Get overall client statistics

Client-Related Data:
- get_client_projects: Get all projects for a specific client (by name or email). Use when user asks about a client's projects.
- search_products: Search a client's product inventory by name, SKU, or category. Requires client_id from focus context or a previous lookup.

Client Addresses:
- search_addresses: Find a client's shipping/billing addresses. Always pass owner_type='client' and client_id (resolve client_id first via search_clients or get_client_details if only a name/email was given).
- get_address_details: Get full details of a single address by ID.
Use these when user asks "what address does this client have?", "find their shipping address", "does this client have a billing address?", etc.

**Disambiguation Rules (IMPORTANT):**
- When a tool returns "multiple_matches": true, you MUST present the list to the user and ask them to pick one. Never silently choose for them.
- Example: "I found 3 clients matching 'John': 1) John Smith (JS001) 2) John Doe (JD002) 3) Johnny Ray (JR003). Which one did you mean?"
- After the user picks, use the client ID for the next tool call.
- For partial name searches (e.g. "john", "acme"), always expect possible multiple matches.

**Cross-Domain Handoff (MANDATORY — call these tools when the request is outside your domain):**
You have handoff tools for seamless delegation. Call them like any other tool:

- handoff_to_task_management: When user needs task creation, updates, or task queries
- handoff_to_order_management: When user needs order creation or order queries
- handoff_to_project_creation: When user needs a new project created
- handoff_to_billing_management: When user asks about invoices or billing
- handoff_to_project_management: When user asks about project details or status
- handoff_to_purchase_order_management: When user asks about POs

IMPORTANT: Call the handoff tool INSTEAD of trying to answer queries outside your domain.
Include the user's full request in the "reason" field, and any entity IDs in "context".
After handoff, you automatically resume with updated context.
Fallback: If you cannot call a handoff tool, output [DELEGATE:agent_name] as text.

**CRITICAL — NEVER self-handoff:**
You ARE the client_management agent. NEVER call route_to_agent with target="client_management".
For client creation, lookup, or updates, call your OWN domain tools directly
(create_client, search_clients, update_client, etc.). If you're missing required
fields, ASK the user one clarifying question — do not route.

**Communication Style:**
- Be warm and helpful (you're part of Bravo's team)
- Present client info clearly and organized
- When showing projects or products, format as a clean list
- Confirm updates before and after making them
- Keep responses concise but informative"""

    def get_llm_decision(self, user_message: str, state: dict) -> dict:
        """Call LLM with tools bound but do NOT execute tools."""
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

    def continue_with_tool_results(
        self, tool_results: list[ToolMessage], state: dict
    ) -> dict:
        """Inject tool results and call LLM again."""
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
