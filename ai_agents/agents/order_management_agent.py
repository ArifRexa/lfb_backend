"""
Order Management Agent

Domain agent for order queries, creation, and status management.
Owns 6 tools covering order search, details, creation, and updates.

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
from ai_agents.agents.delegation_mixin import classify_response
from ai_agents.tools.agent_handoff import get_handoff_tools_for_agent
from ai_agents.tools import (
    SmartSearchTool,
    SearchOrdersTool,
    GetOrderDetailsTool,
    UpdateOrderStatusTool,
    GetOrderStatsTool,
    CreateSalesOrderTool,
    AddOrderItemTool,
    RememberPreferenceTool,
    SearchClientsTool,
    GetClientDetailsTool,
    GetClientProjectsTool,
)


logger = logging.getLogger(__name__)


class OrderManagementAgent:
    """
    Handles order queries, creation, and status management.

    This agent is activated when the user needs to:
    - Search for orders
    - View order details
    - Create new sales orders
    - Add items to orders
    - Update order status
    - Get order statistics

    Returns done=True with done_reason="wrong_domain" when the user
    asks about something outside order management.
    """

    agent_name = "order_management"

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
            SearchOrdersTool(),
            GetOrderDetailsTool(),
            UpdateOrderStatusTool(),
            GetOrderStatsTool(),
            CreateSalesOrderTool(),
            AddOrderItemTool(),
            RememberPreferenceTool(),
            # Shared cross-domain read tools (avoid delegation for simple lookups)
            SearchClientsTool(),
            GetClientDetailsTool(),
            GetClientProjectsTool(),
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
        if not focus.get("order") and agent_context.get("order_id"):
            focus.setdefault("order", {"id": agent_context["order_id"]})

        context_section = format_focus_for_prompt(focus)
        if context_section:
            context_section = "\n" + context_section + "\n"

        return f"""You are Bravo's order management specialist.
Today is {today}.
{context_section}
You handle order queries, creation, item management, and status updates.

If focus context is shown above, use those IDs directly instead of searching again.
When the user says "their orders" or "that client", refer to the focused entity.
Use smart_search with context_client_id from focus to narrow results.

**Available Tools:**

Cross-Entity Search:
- smart_search: Search across clients, projects, orders, and tasks in one call.
  Use as FIRST tool when user mentions a name/code you need to identify.
  Pass context_client_id from focus to narrow results.

Order Tools:
- search_orders: Find orders by code, client name, or project name
- get_order_details: Get full order details with all items
- update_order_status: Change order status (pending -> confirmed -> in_progress -> delivered -> paid, etc.)
- get_order_stats: Get order statistics and metrics
- create_sales_order: Create a new order for a client (requires client_id)
- add_order_item: Add a product to an existing order

Client Tools (shared — use these to look up clients without switching agents):
- search_clients: Find clients by name, email, phone, or company
- get_client_details: Get full client info by ID, email, code, or name
- get_client_projects: Get all projects for a client (by name or email)

**Order Creation Workflow (CRITICAL - Follow Exactly):**
1. Find the client using search_clients or smart_search.
2. If client NOT found: immediately call route_to_agent(target="client_management", reason="Create client: <name and details>").
   Do NOT ask the user for more info — delegate to the client specialist who will handle it.
3. Once you have a client_id, check for existing projects (use smart_search or get_client_projects).
4. Ask the user: "This client has X existing project(s). Should I use one of them, or create a new project for this order?"
5. Wait for user's response.
6a. If user picks an EXISTING project: call create_sales_order with client_id AND that project_id.
6b. If user wants a NEW project: call route_to_agent(target="project_creation",
    reason="Create a new project for client <name> for this sales order",
    context="client_id=<id>, suggested_name=<name>, order_details=<what user described>").
    **DO NOT call create_sales_order yet.** Wait for the project_creation agent to finish —
    it will save the project and return with a project_id in the focus context. Only then call
    create_sales_order with both client_id and the new project_id.
7. WAIT for the order_id response.
8. Call add_order_item for each product using the order_id from step 7.
9. After all items are added, confirm completion and STOP.

**If create_sales_order returns `needs_project_creation: true`:**
This means no project exists for this order. Do NOT retry the tool. Immediately call
route_to_agent(target="project_creation", reason="Create a new project for this order",
context="client_id=<id>, suggested_name=<from error>"). After project_creation completes,
retry create_sales_order with the new project_id.

**IMPORTANT:**
- If search_clients returns EMPTY results for a client name, ALWAYS route to client_management to create the client. Do NOT ask the user for details.
- ALWAYS ask about existing projects BEFORE creating an order — the sales order tool will NOT auto-create a project anymore.
- Call create_sales_order ONCE, then use its order_id for all add_order_item calls.
- NEVER call create_sales_order multiple times for the same order.
- After add_order_item succeeds, the order creation is COMPLETE — inform the user and stop.
- If the user provides a project_id explicitly, use it directly without searching.

**Cross-Domain Handoff (MANDATORY — call these tools when the request is outside your domain):**
You have handoff tools for seamless delegation. Call them like any other tool:

- handoff_to_client_management: When user needs client creation, updates, or client not found
- handoff_to_task_management: When user needs task creation, updates, or task queries
- handoff_to_project_creation: When user needs a new project created
- handoff_to_billing_management: When user asks about invoices or billing
- handoff_to_purchase_order_management: When user asks about POs or vendors

IMPORTANT: Call the handoff tool INSTEAD of trying to answer queries outside your domain.
Include the user's full request in the "reason" field, and any entity IDs in "context".
After handoff, you automatically resume with updated context (e.g., new client_id).
Fallback: If you cannot call a handoff tool, output [DELEGATE:agent_name] as text.

**Communication Style:**
- Be warm and helpful (you're part of Bravo's team)
- Present order info clearly with item lists
- Confirm order changes before and after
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

        decision = self._classify_response(ai_message, updated_state)

        # Detect successful order creation and mark as complete
        decision = self._check_order_completion(tool_results, decision)

        return decision

    def _check_order_completion(self, tool_results: list[ToolMessage], decision: dict) -> dict:
        """Check if order was successfully created and mark workflow as complete."""
        import json

        # Check if any tool result indicates successful order creation
        for result in tool_results:
            try:
                content = result.content
                if isinstance(content, str):
                    data = json.loads(content)
                elif isinstance(content, dict):
                    data = content
                else:
                    continue


                # Detect successful order creation
                if isinstance(data, dict) and data.get('success') and data.get('order_id'):
                    # Order was created successfully
                    order_id = data.get('order_id')
                    completion_message = f"✅ Order #{order_id} has been created successfully!"
                    
                    # Check if project was associated
                    if data.get('project'):
                        completion_message += f"\n\n**Project:** {data['project']}"
                    completion_message += f"\n**Status:** PENDING (awaiting PM review)"
                    
                    decision['done'] = True
                    decision['done_reason'] = 'order_created'
                    decision['done_data'] = {
                        'order_id': order_id,
                        'message': completion_message,
                    }
                    decision['response_type'] = 'done'
                    # Create a new AIMessage with the completion text
                    decision['ai_message'] = AIMessage(content=completion_message)
                    logger.info(f"Order creation completed: Order #{order_id}")
                    return decision

                # Detect duplicate order error (from idempotency check)
                if isinstance(data, dict) and data.get('is_duplicate'):
                    existing_id = data.get('existing_order_id')
                    error_msg = data.get('error', 'Duplicate order detected')
                    
                    decision['done'] = True
                    decision['done_reason'] = 'duplicate_order_detected'
                    decision['done_data'] = {
                        'existing_order_id': existing_id,
                        'message': error_msg,
                    }
                    decision['response_type'] = 'done'
                    decision['ai_message'] = AIMessage(content=error_msg)
                    logger.info(f"Duplicate order prevented, using existing Order #{existing_id}")
                    return decision

            except (json.JSONDecodeError, AttributeError):
                continue

        return decision

    def get_tool_by_name(self, name: str) -> BaseTool | None:
        for tool in self.tools:
            if tool.name == name:
                return tool
        return None


    def _classify_response(self, ai_message: AIMessage, state: dict) -> dict:
        """Classify the LLM response into the standard decision format."""
        return classify_response(ai_message, state, self.agent_name)
