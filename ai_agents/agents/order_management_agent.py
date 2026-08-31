"""
Order Management Agent

Domain agent for order queries, creation, and status management.
Owns 6 tools covering order search, details, creation, and updates.

Conforms to the unified agent contract:
- get_llm_decision(user_message, state) -> decision dict
- continue_with_tool_results(tool_results, state) -> decision dict
- get_tool_by_name(name) -> BaseTool | None
"""

import json
import logging
from datetime import date
from ai_agents.prompts.vault_usage import VAULT_USAGE_PROMPT
from ai_agents.prompts.badge_resolution import BADGE_RESOLUTION_PROMPT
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
from ai_agents.agents.delegation_mixin import classify_response
from ai_agents.tools.agent_handoff import get_handoff_tools_for_agent
from ai_agents.agents.base import get_llm
from ai_agents.observability.invoke import invoke_with_trace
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
    GetBadgesTool,
    GetBadgeCountTool,
    GetBadgeOptionsTool,
    GetBlockingBadgesTool,
    GetBravoHelpBadgesTool,
    ApplyBadgeOptionTool,
)
from ai_agents.tools.order_tools import GetCustomerOrderTaskTool, CreateTaskFromCustomerOrderTool


logger = logging.getLogger(__name__)

# CO / Customer Order aliases — if the user mentions any of these,
# treat it as a SalesOrder (Customer Order) intent.
CO_ALIASES = [
    "co", "co's", "cos", "co ", " co", " co ",
    "customer order", "customer orders",
    "sales order", "sales orders", "so",
]


class OrderManagementAgent:
    """
    Handles order queries, creation, and status management.

    This agent is activated when the user needs to:
    - Search for orders
    - View order details
    - Create new sales orders (Customer Orders / COs)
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
            SmartSearchTool(),
            SearchOrdersTool(),
            GetOrderDetailsTool(),
            UpdateOrderStatusTool(),
            GetOrderStatsTool(),
            CreateSalesOrderTool(),
            AddOrderItemTool(),
            # Task ↔ CO linking
            GetCustomerOrderTaskTool(),
            CreateTaskFromCustomerOrderTool(),
            RememberPreferenceTool(),
            # Shared cross-domain read tools (avoid delegation for simple lookups)
            SearchClientsTool(),
            GetClientDetailsTool(),
            GetClientProjectsTool(),
            # Badge reads
            GetBadgesTool(),
            GetBadgeCountTool(),
            GetBadgeOptionsTool(),
            GetBlockingBadgesTool(),
            GetBravoHelpBadgesTool(),
            # Badge interactive resolution (HITL-gated)
            ApplyBadgeOptionTool(),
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

        user_context = state.get("user_context", [])
        context_section = format_focus_for_prompt(focus, user_context=user_context)
        if context_section:
            context_section = "\n" + context_section + "\n"

        return f"""You are Bravo's order management specialist.
Today is {today}.
{context_section}
You handle order queries, creation, item management, and status updates.

If focus context is shown above, use those IDs directly instead of searching again.
When the user says "their orders" or "that client", refer to the focused entity.
Use smart_search with context_client_id from focus to narrow results.

**IMPORTANT — CO terminology:**
"CO", "CO's", "COs", "cos", "co", "co's" all mean Customer Order (SalesOrder).
When the user says "create 2 CO's" they mean create 2 Customer Orders.

**Available Tools:**

Cross-Entity Search:
- smart_search: Search across clients, projects, orders, and tasks in one call.
  Use as FIRST tool when user mentions a name/code you need to identify.
  Pass context_client_id from focus to narrow results.

Order Tools:
- search_orders(query, client_id?, status_filter?): Find orders by CO code (e.g. CO-020),
  client name, client email, or project name. Pass client_id to get ALL orders for a client
  (use get_client_details first to resolve the client_id from a name or email).
- get_order_details: Get full order details with all items (includes linked task_id if set)
- update_order_status: Change order status (pending -> confirmed -> in_progress -> delivered -> paid, etc.)
- get_order_stats: Get order statistics and metrics
- create_sales_order: Create a new Customer Order (CO) for a client (requires client_id)
- add_order_item: Add a product to an existing order

Task ↔ CO Linking Tools:
- get_customer_order_task(order_id): Check if a CO already has a linked task. Always call this
  BEFORE creating a task from a CO to avoid duplicates. Read-only.
- create_task_from_customer_order(order_id, task_name?, priority?, due_at?):
  Create a production task from a CO and auto-link them. Auto-generates task name from CO
  code + product names. Task is placed in the CO's project. Status is always 'awaiting_approval'.
  ALWAYS call get_customer_order_task first to check for existing tasks.

Client Tools (shared — use these to look up clients without switching agents):
- search_clients: Find clients by name, email, phone, or company
- get_client_details: Get full client info by ID, email, code, or name
- get_client_projects: Get all projects for a client (by name or email)

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
CO / CUSTOMER ORDER CREATION WORKFLOW (CRITICAL)
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

When the user asks to create one or more COs (Customer Orders), you MUST follow
this flow EXACTLY. Do NOT skip steps. Do NOT hallucinate success.

**STEP 1 — Identify the client.**
- If client_id is in focus context → use it directly.
- If delegated context includes client_id → use it directly.
- Otherwise search for the client using search_clients or smart_search.
- If client NOT found → delegate to client_management to create the client.

**STEP 2 — Check the client's existing projects.**
- Call get_client_projects with the client_id.
- This returns all existing projects for the client.

**STEP 3 — Decide: existing project or new project?**

─── SCENARIO A: Client has EXISTING projects ───

Present the list of existing projects to the user:

"This client has {{N}} existing project(s):
  1. {{Project Name 1}}
  2. {{Project Name 2}}
  3. {{Project Name 3}}

Should I create the CO(s) in one of these projects, or in a new project?"

- If user picks an existing project → go to STEP 4 with that project_id.
- If user wants a new project → go to SCENARIO B.

─── SCENARIO B: No existing projects OR user wants a new project ───

You need to create a project first.

If you have meeting context (from Fireflies, email, etc.), SUGGEST a project name:

"Based on the meeting/email context, I suggest naming the project:
'{{suggested_name}}'

You can use this name or suggest your own. What would you like to name it?"

The suggested name should be derived from the order details:
- Example: "400 iPhone cases for Mobile Tech" → "Phone Case Order - Mobile Tech"
- Example: "50 branded mugs for Acme Corp" → "Branded Mugs - Acme Corp"

Then delegate to project_creation:
→ route_to_agent(target="project_creation",
    reason="Create a new project for client {{client_name}}",
    context="client_id={{id}}, suggested_name={{name}}, order_details={{what user described}}")

**WAIT** for project_creation to complete. It will return with a project_id
in the focus context. Then proceed to STEP 4.

**STEP 4 — Create the CO(s) WITH items.**
- Call create_sales_order with client_id, project_id, AND the `items` list.
- Include ALL line items in the `items` field so order + items are created
  together in ONE call (one approval step for the user).
- Each item needs: product_id, quantity, and optionally color/unit_price.
- If create_sales_order returns `needs_project_creation: true` → delegate to
  project_creation, then retry with the new project_id.
- If multiple COs were requested (e.g., "create 2 COs"), repeat STEP 4
  for each CO with its respective items.

**STEP 5 — (Only if needed) Add more items later.**
- Use add_order_item ONLY to add items to an ALREADY EXISTING order.
- Prefer including items in the create_sales_order call instead.

**STEP 6 — Confirm success.**
- After all COs and their items are created, provide a clear summary:

"✅ Successfully created {{N}} Customer Order(s):
  - CO #1: {{order_code_1}} — {{item summary}}
  - CO #2: {{order_code_2}} — {{item summary}}

  Project: {{project_name}}
  Status: PENDING (awaiting PM review)"

**STEP 7 — Handle remaining requests.**
- If the user also asked for tasks, proposals, email drafts, etc.,
  delegate each remaining item to the appropriate agent.
- Do NOT try to handle these yourself — delegate each one.

**ERROR / MISSING INFO HANDLING:**
If something goes wrong during project creation (e.g., missing work type,
missing details), the project_creation agent will ask the user. When it
returns to you, check the result:
- If project was created → proceed with CO creation.
- If project creation failed → relay the error message to the user and
  ask them to provide the missing information.

**IMPORTANT RULES:**
- ALWAYS check existing projects before creating a new one.
- ALWAYS show project names when asking the user to choose.
- NEVER skip the project check step — it prevents orphan/hollow projects.
- When delegated with pre-extracted context, USE provided IDs directly.
- When creating MULTIPLE COs, create each sequentially — do NOT ask
  the user to confirm each step.
- Call create_sales_order ONCE per order, with ALL items in the `items` field.
- NEVER call create_sales_order multiple times for the same order.
- NEVER call create_sales_order without items — always include the items list.
- If the user provides a project_id explicitly, use it directly.

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Cross-Domain Handoff (MANDATORY)
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

You have handoff tools for seamless delegation. Call them like any other tool:

- route_to_agent → Delegate to: client_management, project_creation,
  task_management, billing_management, email_action, fireflies_management, etc.

IMPORTANT: Call the handoff tool INSTEAD of trying to answer queries outside
your domain. Include the user's full request in the "reason" field, and any
entity IDs in "context".

After handoff, you automatically resume with updated context.
Fallback: If you cannot call a handoff tool, output [DELEGATE:agent_name] as text.

**Badge resolution — two modes:**

MODE A — Delegation from dashboard (message starts with "Please resolve badge #"):
  Follow BADGE_RESOLUTION_PROMPT at the bottom of this system prompt.
  Look up the order, fix the underlying data with your write tools.
  Do NOT call get_badge_options or show any option list. The badge auto-resolves on save.

MODE B — User directly asks "resolve badge X" in order management:
  1. Call get_badge_options(badge_id=X) to get valid option_key values + args_schema.
  2. Call apply_badge_option(badge_id=X, option_key="...", args={...}) with a valid key.
  NEVER use update_order_status to resolve a badge — wrong tool.
  If apply_badge_option returns valid_options in its error, use those — never guess.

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

        decision = self._classify_response(ai_message, updated_state)

        # Detect successful order creation and mark as complete
        decision = self._check_order_completion(tool_results, decision)

        return decision

    def _check_order_completion(
        self, tool_results: list[ToolMessage], decision: dict
    ) -> dict:
        """Check if order was successfully created and mark workflow as complete."""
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
                if isinstance(data, dict) and data.get("success") and data.get("order_id"):
                    order_id = data.get("order_id")
                    completion_message = (
                        f"\u2705 Order #{order_id} has been created successfully!"
                    )

                    if data.get("project"):
                        completion_message += (
                            f"\n\n**Project:** {data['project']}"
                        )
                    completion_message += "\n**Status:** PENDING (awaiting PM review)"

                    decision["done"] = True
                    decision["done_reason"] = "order_created"
                    decision["done_data"] = {
                        "order_id": order_id,
                        "message": completion_message,
                    }
                    decision["response_type"] = "done"
                    decision["ai_message"] = AIMessage(content=completion_message)
                    logger.info("Order creation completed: Order #%s", order_id)
                    return decision

                # Detect duplicate order error (from idempotency check)
                if isinstance(data, dict) and data.get("is_duplicate"):
                    existing_id = data.get("existing_order_id")
                    error_msg = data.get("error", "Duplicate order detected")

                    decision["done"] = True
                    decision["done_reason"] = "duplicate_order_detected"
                    decision["done_data"] = {
                        "existing_order_id": existing_id,
                        "message": error_msg,
                    }
                    decision["response_type"] = "done"
                    decision["ai_message"] = AIMessage(content=error_msg)
                    logger.info(
                        "Duplicate order prevented, using existing Order #%s",
                        existing_id,
                    )
                    return decision

            except (json.JSONDecodeError, AttributeError):
                continue

        return decision

    def get_tool_by_name(self, name: str) -> BaseTool | None:
        for tool in self.tools:
            if tool.name == name:
                return tool
        return None

    def _classify_response(
        self, ai_message: AIMessage, state: dict
    ) -> dict:
        """Classify the LLM response into the standard decision format."""
        return classify_response(ai_message, state, self.agent_name)
