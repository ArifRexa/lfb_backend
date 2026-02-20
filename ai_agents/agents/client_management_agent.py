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

from django.conf import settings

from langchain_openai import ChatOpenAI
from langchain_core.messages import (
    AIMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)
from langchain.tools import BaseTool

from ai_agents.utils.messages import sanitize_messages, limit_message_history
from ai_agents.context.focus import format_focus_for_prompt
from ai_agents.tools import (
    SmartSearchTool,
    SearchClientsTool,
    GetClientDetailsTool,
    UpdateClientTool,
    GetClientOrdersTool,
    GetClientStatsTool,
    GetClientProjectsTool,
    SearchProductsTool,
    RememberPreferenceTool,
)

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
        self.llm = ChatOpenAI(
            model=model_name,
            temperature=temperature,
            max_tokens=1500,
            api_key=settings.OPENAI_API_KEY,
        )
        self.tools = self._get_tools()

    def _get_tools(self) -> list[BaseTool]:
        return [
            SmartSearchTool(),
            SearchClientsTool(),
            GetClientDetailsTool(),
            UpdateClientTool(),
            GetClientOrdersTool(),
            GetClientStatsTool(),
            GetClientProjectsTool(),
            SearchProductsTool(),
            RememberPreferenceTool(),
        ]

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

        return f"""You are Scout's client management specialist.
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
- get_client_orders: Get all orders for a specific client
- get_client_stats: Get overall client statistics

Client-Related Data:
- get_client_projects: Get all projects for a specific client (by name or email). Use when user asks about a client's projects.
- search_products: Search a client's product inventory by name, SKU, or category. Requires client_id from focus context or a previous lookup.

**Disambiguation Rules (IMPORTANT):**
- When a tool returns "multiple_matches": true, you MUST present the list to the user and ask them to pick one. Never silently choose for them.
- Example: "I found 3 clients matching 'John': 1) John Smith (JS001) 2) John Doe (JD002) 3) Johnny Ray (JR003). Which one did you mean?"
- After the user picks, use the client ID for the next tool call.
- For partial name searches (e.g. "john", "acme"), always expect possible multiple matches.

**When to signal wrong domain (CRITICAL):**
If the user asks about something you CANNOT handle with your tools, you MUST include the marker [DONE:wrong_domain] in your response.
Examples that need [DONE:wrong_domain]:
- "give me task details" → you don't have task detail tools → [DONE:wrong_domain]
- "update the task status" → you don't have task tools → [DONE:wrong_domain]
- "create an order" → you don't have order creation tools → [DONE:wrong_domain]
- "show project tasks" → you don't have project task tools → [DONE:wrong_domain]
NEVER say "I can't help" or "unable to assist" WITHOUT also including [DONE:wrong_domain].
The marker tells the system to route to the right specialist automatically.

**Communication Style:**
- Be warm and helpful (you're part of Scout's team)
- Present client info clearly and organized
- When showing projects or products, format as a clean list
- Confirm updates before and after making them
- Keep responses concise but informative"""

    def get_llm_decision(self, user_message: str, state: dict) -> dict:
        """Call LLM with tools bound but do NOT execute tools."""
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

    def continue_with_tool_results(
        self, tool_results: list[ToolMessage], state: dict
    ) -> dict:
        """Inject tool results and call LLM again."""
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

    # Phrases that indicate the LLM is declining a request outside its domain
    # but forgot to include the [DONE:wrong_domain] marker.
    _WRONG_DOMAIN_PHRASES = [
        "unable to assist",
        "can't help with",
        "cannot help with",
        "not my area",
        "outside my scope",
        "beyond my capabilities",
        "i'm not able to",
        "i am not able to",
        "reach out to someone",
        "not within my domain",
    ]

    def _classify_response(self, ai_message: AIMessage, state: dict) -> dict:
        """Classify the LLM response into the standard decision format."""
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

        # Fallback: detect implicit wrong_domain when LLM forgot the marker
        if not done and not tool_calls and content:
            content_lower = content.lower()
            if any(phrase in content_lower for phrase in self._WRONG_DOMAIN_PHRASES):
                done = True
                done_reason = "wrong_domain"
                logger.debug(
                    "[%s] Implicit wrong_domain detected in response", self.agent_name
                )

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
