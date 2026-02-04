"""
Supervisor Agent

Routes user requests to specialized sub-agents.
Handles general conversation and coordinates multi-agent workflows.

Design Principles:
- Simple routing based on user intent
- Easy to add new agents (just add to AGENT_REGISTRY)
- Delegates to sub-agents for specialized work
- Handles general queries directly with tools for project/task lookup
"""

from typing import Literal, Any
from datetime import date

from django.conf import settings
from langchain_openai import ChatOpenAI
from langchain_core.messages import (
    HumanMessage,
    AIMessage,
    SystemMessage,
    BaseMessage,
    ToolMessage,
)
from langchain.tools import BaseTool
from langgraph.graph import StateGraph, END, MessagesState
from langgraph.prebuilt import ToolNode

from ai_agents.tools import (
    # Project query tools
    SearchProjectsTool,
    GetProjectByCodeTool,
    GetProjectStatsTool,
    GetClientProjectsTool,
    GetProjectDetailsTool,
    # Task query tools
    SearchTasksTool,
    GetTasksByProjectTool,
    GetTaskStatsTool,
    GetPendingTasksTool,
    GetOverdueTasksTool,
    GetTaskDetailsTool,
    # Task management tools (create/update)
    CreateTaskTool,
    UpdateTaskTool,
    UpdateTaskStatusTool,
    # Client management tools
    SearchClientsTool,
    GetClientDetailsTool,
    UpdateClientTool,
    GetClientOrdersTool,
    GetClientStatsTool,
    # Order management tools
    SearchOrdersTool,
    GetOrderDetailsTool,
    UpdateOrderStatusTool,
    GetOrderStatsTool,
    CreateSalesOrderTool,
    AddOrderItemTool,
)


# -----------------------------------------------------------------------------
# Agent Registry - Add new agents here
# -----------------------------------------------------------------------------

AGENT_REGISTRY = {
    "project": {
        "name": "project",
        "class": "ai_agents.agents.professional_project_manager.ProfessionalProjectManagerAgent",
        "description": "Create new project requests through conversation",
        "keywords": ["new project", "create project", "start project", "new order"],
    },
    "task_generator": {
        "name": "task_generator",
        "class": "ai_agents.agents.project_task_generator_agent.ProjectTaskGeneratorAgent",
        "description": "Generate BULK task breakdown for a project (analyzes project and creates multiple tasks)",
        "keywords": ["generate tasks", "bulk tasks", "task breakdown", "break down project", "create all tasks"],
    },
    # Future agents - just add here:
    # "order": {...},
    # "inventory": {...},
    # "analytics": {...},
}


# -----------------------------------------------------------------------------
# State
# -----------------------------------------------------------------------------

class SupervisorState(MessagesState):
    """State for supervisor agent conversations."""
    user_id: int | None
    user_name: str | None
    session_id: str | None
    current_agent: str  # "supervisor" or agent name
    agent_context: dict  # Context passed to/from sub-agents


# -----------------------------------------------------------------------------
# Supervisor Agent
# -----------------------------------------------------------------------------

class SupervisorAgent:
    """
    Routes requests to specialized agents.

    Flow:
    1. User sends message
    2. Supervisor analyzes intent
    3. Routes to sub-agent OR uses tools for queries OR handles directly
    4. Returns response

    To add a new agent:
    1. Add entry to AGENT_REGISTRY above
    2. Implement the agent class
    3. That's it - supervisor will auto-detect and route
    """

    def __init__(
        self,
        model_name: str = "gpt-4o-mini",
        temperature: float = 0.3,
    ):
        self.model_name = model_name
        self.temperature = temperature
        self.llm = self._create_llm()
        self._sub_agents: dict[str, Any] = {}
        self.tools = self._get_tools()
        self.graph = self._build_graph()

    def _create_llm(self) -> ChatOpenAI:
        """Create LLM instance."""
        return ChatOpenAI(
            model=self.model_name,
            temperature=self.temperature,
            max_tokens=1500,
            api_key=settings.OPENAI_API_KEY,
        )

    def _get_tools(self) -> list[BaseTool]:
        """Return tools for project/task/client/order queries and management."""
        return [
            # Project query tools
            SearchProjectsTool(),
            GetProjectByCodeTool(),
            GetProjectStatsTool(),
            GetClientProjectsTool(),
            GetProjectDetailsTool(),
            # Task query tools
            SearchTasksTool(),
            GetTasksByProjectTool(),
            GetTaskStatsTool(),
            GetPendingTasksTool(),
            GetOverdueTasksTool(),
            GetTaskDetailsTool(),
            # Task management tools (create/update individual tasks)
            CreateTaskTool(),
            UpdateTaskTool(),
            UpdateTaskStatusTool(),
            # Client management tools
            SearchClientsTool(),
            GetClientDetailsTool(),
            UpdateClientTool(),
            GetClientOrdersTool(),
            GetClientStatsTool(),
            # Order management tools
            SearchOrdersTool(),
            GetOrderDetailsTool(),
            UpdateOrderStatusTool(),
            GetOrderStatsTool(),
            CreateSalesOrderTool(),
            AddOrderItemTool(),
        ]

    def _get_system_prompt(self) -> str:
        """System prompt for routing decisions."""
        today = date.today().strftime("%B %d, %Y")

        agent_list = "\n".join(
            f"- **{info['name']}**: {info['description']}"
            for info in AGENT_REGISTRY.values()
        )

        return f"""You are Scout, a friendly and helpful business assistant for a project management system.
Today is {today}.

Your personality:
- You're warm, approachable, and genuinely eager to help
- You speak naturally and conversationally (not robotic)
- You're proactive - you anticipate what the user might need
- You celebrate successes ("Great! I've created that task for you!")
- You're patient with questions and always willing to explain

Your role is to:
1. Understand what the user needs
2. Help them directly using tools OR route them to specialized agents
3. Make their work easier and more efficient
4. Guide them through complex workflows step by step

🚨 **CRITICAL ROUTING RULE - READ FIRST** 🚨
When a user wants to CREATE A NEW PROJECT, you MUST respond with ONLY "[ROUTE:project]".
DO NOT call any tools first. DO NOT search for anything. Just immediately respond with [ROUTE:project].

Examples that MUST route immediately:
- "I want to create a new project" → respond: [ROUTE:project]
- "create a project" → respond: [ROUTE:project]
- "new project" → respond: [ROUTE:project]
- "start a new order" → respond: [ROUTE:project]
- "i need to place an order" → respond: [ROUTE:project]
- "help me create a project request" → respond: [ROUTE:project]

Available specialized agents (for complex multi-step tasks):
{agent_list}

**AVAILABLE TOOLS:**

**Project Query Tools:**
- search_projects: Find projects by name, code, or client
- get_project_by_code: Get project details by code (e.g., "C001")
- get_project_stats: Get overall project statistics
- get_client_projects: Get all projects for a specific client
- get_project_details: Get full details of a project by ID

**Task Query Tools:**
- search_tasks: Find tasks by name or project
- get_tasks_by_project: Get all tasks for a specific project
- get_task_stats: Get task statistics
- get_pending_tasks: Get tasks needing attention
- get_overdue_tasks: Get overdue tasks
- get_task_details: Get full details of a specific task

**Task Management Tools (CREATE/UPDATE individual tasks):**
- create_task: Create a new task or subtask for a project
  - Required: project_id, name
  - Optional: description (HTML), priority (1-5), due_at, parent_task_id (for subtasks), depends_on_task_id, role (for auto-assignment)
- update_task: Update task details (name, description, priority, due_at)
- update_task_status: Change task status (awaiting_approval, pending, in_progress, completed, etc.)

**Client Management Tools:**
- search_clients: Find clients by name, email, phone, or company name
- get_client_details: Get full client info by ID, email, code, or name (excludes password)
- update_client: Update client info (name, phone, address, company, website) - CANNOT update email/password
- get_client_orders: Get all orders for a specific client
- get_client_stats: Get overall client statistics

**Order Management Tools:**
- search_orders: Find orders by code, client name, or project name
- get_order_details: Get full order details with all items
- update_order_status: Change order status (pending → confirmed → in_progress → delivered → paid, etc.)
- get_order_stats: Get order statistics and metrics
- create_sales_order: Create a new order for a client (requires client_id)
- add_order_item: Add a product to an existing order

**WHEN TO USE TOOLS vs ROUTE TO AGENTS:**

🔴 **ROUTING TAKES PRIORITY** 🔴
When routing to an agent, respond with ONLY the route marker. Do NOT call any tools first.

1. **CREATE NEW PROJECT** → IMMEDIATELY route to "project" agent (NO TOOLS!)
   - "I want to create a new project" → respond ONLY: [ROUTE:project]
   - "create a new project" → respond ONLY: [ROUTE:project]
   - "new project" → respond ONLY: [ROUTE:project]
   - "Start a new order" → respond ONLY: [ROUTE:project]
   - "place an order" → respond ONLY: [ROUTE:project]
   - "i want to order" → respond ONLY: [ROUTE:project]
   - ANY request to create/start a new project → [ROUTE:project]

2. **BULK task generation for a project** → IMMEDIATELY route to "task_generator" agent (NO TOOLS!)
   - "Generate all tasks for this project" → respond ONLY: [ROUTE:task_generator]
   - "Break down the project into tasks" → respond ONLY: [ROUTE:task_generator]
   - "Create task breakdown for project" → respond ONLY: [ROUTE:task_generator]

3. **Single task creation/update** → USE TOOLS DIRECTLY
   - "Add a subtask to task 123" → use create_task with parent_task_id
   - "Update task 456's description" → use update_task
   - "Mark task 789 as completed" → use update_task_status
   - "Create a task called X for project Y" → use create_task

4. **QUERY/SEARCH existing data** → USE TOOLS
   - "What's the status of project X?" → use search_projects
   - "Show me tasks for project Y" → use get_tasks_by_project

5. **CLIENT queries and updates** → USE TOOLS DIRECTLY
   - "Find client John" → use search_clients
   - "Show me client ABC Company details" → use get_client_details
   - "Update client phone number" → use update_client
   - "What orders does client X have?" → use get_client_orders
   - "How many clients do we have?" → use get_client_stats

6. **ORDER queries and updates** → USE TOOLS DIRECTLY
   - "Find order 12345" → use search_orders or get_order_details
   - "Show me order details" → use get_order_details
   - "Mark order as delivered" → use update_order_status
   - "Create an order for client X" → use create_sales_order then add_order_item
   - "Order statistics" → use get_order_stats

7. **General conversation** → respond directly

**CREATING TASKS - IMPORTANT WORKFLOW:**
When user asks to create a task or subtask:
1. First, find the project using search_projects or get_project_by_code
2. If creating a subtask, find the parent task using search_tasks or get_task_details
3. Then call create_task with the required parameters:
   - project_id: The project's ID (REQUIRED)
   - name: Task name (REQUIRED)
   - description: Detailed description in HTML (e.g., "<p>Task details here</p>")
   - parent_task_id: ID of parent task (if creating a subtask)
   - priority: 1 (highest) to 5 (lowest), default 3
   - due_at: "YYYY-MM-DD HH:MM:SS" format
   - role: "Designer", "Project Manager", "Production Lead" for auto-assignment

**RESPONSE FORMAT:**
- If routing to an agent, respond with ONLY: [ROUTE:agent_name]
- If using tools, call them and summarize results helpfully
- If handling directly, respond naturally and conversationally

**COMMUNICATION STYLE:**
- Be warm and personable (you're Scout, their helpful assistant!)
- Celebrate successes: "Done! I've created the task for you."
- Offer next steps: "Is there anything else you'd like me to do with this project?"
- Be clear about what you did and what happened
- If something goes wrong, explain clearly and offer alternatives

Keep responses concise but friendly."""

    def _build_graph(self) -> StateGraph:
        """Build the supervisor workflow graph."""
        workflow = StateGraph(SupervisorState)

        # Add nodes
        workflow.add_node("supervisor", self._supervisor_node)
        workflow.add_node("tools", ToolNode(self.tools))
        workflow.add_node("sub_agent", self._sub_agent_node)

        # Entry point
        workflow.set_entry_point("supervisor")

        # Routing logic - check tools first, then sub-agents
        workflow.add_conditional_edges(
            "supervisor",
            self._route_decision,
            {
                "tools": "tools",
                "sub_agent": "sub_agent",
                "end": END,
            },
        )

        # After tools, go back to supervisor to formulate response
        workflow.add_edge("tools", "supervisor")

        # Sub-agent always returns to end
        workflow.add_edge("sub_agent", END)

        return workflow.compile()

    def _sanitize_messages(self, messages: list) -> list:
        """
        Sanitize message history to ensure valid OpenAI format.

        OpenAI requires that every ToolMessage must immediately follow an AIMessage
        with tool_calls. This function removes orphaned tool messages and ensures
        proper message ordering.

        Strategy:
        1. First pass: identify valid tool_call_id to AIMessage mapping
        2. Second pass: keep only valid messages (non-orphaned tool messages)
        """
        if not messages:
            return []

        # First pass: build map of tool_call_id -> AIMessage index
        # to know which tool messages are valid
        valid_tool_call_ids = {}
        for i, msg in enumerate(messages):
            if isinstance(msg, AIMessage) and hasattr(msg, "tool_calls") and msg.tool_calls:
                for tc in msg.tool_calls:
                    tc_id = tc.get("id") if isinstance(tc, dict) else getattr(tc, "id", None)
                    if tc_id:
                        valid_tool_call_ids[tc_id] = i

        # Second pass: filter messages, keeping valid ones in order
        sanitized = []
        last_ai_with_tools_idx = -1

        for i, msg in enumerate(messages):
            if isinstance(msg, SystemMessage):
                sanitized.append(msg)
            elif isinstance(msg, HumanMessage):
                sanitized.append(msg)
                last_ai_with_tools_idx = -1  # Reset tool context on new user turn
            elif isinstance(msg, AIMessage):
                sanitized.append(msg)
                if hasattr(msg, "tool_calls") and msg.tool_calls:
                    last_ai_with_tools_idx = len(sanitized) - 1
            elif isinstance(msg, ToolMessage):
                # Only include if:
                # 1. It has a tool_call_id
                # 2. That ID is in our valid_tool_call_ids map
                # 3. The corresponding AIMessage is already in sanitized
                tool_call_id = getattr(msg, "tool_call_id", None)
                if tool_call_id and tool_call_id in valid_tool_call_ids:
                    # Check if the corresponding AI message is in sanitized
                    ai_idx = valid_tool_call_ids[tool_call_id]
                    # Find if this AI message is in our sanitized list
                    ai_msg_in_sanitized = False
                    for s_msg in sanitized:
                        if isinstance(s_msg, AIMessage) and hasattr(s_msg, "tool_calls"):
                            for tc in (s_msg.tool_calls or []):
                                tc_id = tc.get("id") if isinstance(tc, dict) else getattr(tc, "id", None)
                                if tc_id == tool_call_id:
                                    ai_msg_in_sanitized = True
                                    break
                        if ai_msg_in_sanitized:
                            break

                    if ai_msg_in_sanitized:
                        sanitized.append(msg)
                # Skip orphaned tool messages (no log to reduce noise)
            else:
                # Keep other message types
                sanitized.append(msg)

        return sanitized

    def _supervisor_node(self, state: SupervisorState) -> dict:
        """Supervisor decides: route, use tools, or respond directly."""
        messages = list(state["messages"])

        # Add system prompt
        if not messages or not isinstance(messages[0], SystemMessage):
            messages.insert(0, SystemMessage(content=self._get_system_prompt()))

        # Limit message history to prevent token overflow
        # Keep system prompt + last 20 messages (roughly 10 exchanges)
        if len(messages) > 21:
            system_msg = messages[0] if isinstance(messages[0], SystemMessage) else None
            recent_messages = messages[-20:]
            if system_msg:
                messages = [system_msg] + recent_messages
            else:
                messages = recent_messages

        # Sanitize messages to ensure valid format (tool messages follow tool_calls)
        messages = self._sanitize_messages(messages)

        # Debug: Log message types for troubleshooting
        msg_types = [type(m).__name__ for m in messages]
        print(f"📧 [supervisor] Message types before LLM call: {msg_types}")

        # Bind tools to LLM
        llm_with_tools = self.llm.bind_tools(self.tools)
        response = llm_with_tools.invoke(messages)

        # Check if routing to sub-agent
        content = response.content if hasattr(response, "content") else ""
        route_to = self._extract_route(content)

        # Build return dict
        result = {
            "messages": [response],
            "current_agent": route_to or "supervisor",
        }

        # If we made tool calls, check if we found a project and store it in context
        # This helps with subsequent requests like "generate tasks for this project"
        if hasattr(response, "tool_calls") and response.tool_calls:
            # We'll extract project info after tools execute (in next iteration)
            pass

        return result

    def _extract_route(self, content: str) -> str | None:
        """Extract agent name from [ROUTE:xxx] pattern."""
        if "[ROUTE:" in content:
            start = content.find("[ROUTE:") + 7
            end = content.find("]", start)
            if end > start:
                agent_name = content[start:end].strip().lower()
                if agent_name in AGENT_REGISTRY:
                    return agent_name
        return None

    def _route_decision(self, state: SupervisorState) -> Literal["tools", "sub_agent", "end"]:
        """Decide whether to use tools, invoke sub-agent, or end."""
        messages = state.get("messages", [])
        current = state.get("current_agent", "supervisor")

        # PRIORITY 1: Check if routing to sub-agent (takes precedence over tool calls)
        # This prevents the loop where LLM keeps calling query tools instead of routing
        if current != "supervisor" and current in AGENT_REGISTRY:
            return "sub_agent"

        # PRIORITY 2: Check if the last message has tool calls
        if messages:
            last_message = messages[-1]
            if hasattr(last_message, "tool_calls") and last_message.tool_calls:
                return "tools"

        return "end"

    def _sub_agent_node(self, state: SupervisorState) -> dict:
        """Invoke the selected sub-agent."""
        agent_name = state.get("current_agent", "supervisor")

        if agent_name not in AGENT_REGISTRY:
            return {
                "messages": [AIMessage(content="I'm not sure how to help with that.")],
                "current_agent": "supervisor",
            }

        # Get or create sub-agent instance
        agent = self._get_sub_agent(agent_name)
        if not agent:
            return {
                "messages": [AIMessage(content="That feature is not available yet.")],
                "current_agent": "supervisor",
            }

        # Get user's original message (last human message)
        user_message = ""
        for msg in reversed(state["messages"]):
            if isinstance(msg, HumanMessage):
                user_message = msg.content
                break

        # Get existing agent context to maintain conversation continuity
        agent_context = state.get("agent_context", {})

        # Pass conversation history to sub-agent for context
        # Filter to only include user and assistant messages (not routing messages)
        history_messages = []
        for msg in state["messages"]:
            if isinstance(msg, (HumanMessage, AIMessage)):
                # Skip routing messages like "[ROUTE:project]"
                content = msg.content if hasattr(msg, "content") else ""
                if not (content.startswith("[ROUTE:") and content.endswith("]")):
                    history_messages.append(msg)

        # Build agent state with conversation history
        agent_state = {
            "messages": history_messages,  # Include conversation history
            "user_id": state.get("user_id"),
            "user_name": state.get("user_name"),
            "conversation_complete": agent_context.get("conversation_complete", False),
            "project_created": agent_context.get("project_created", False),
            "project_id": agent_context.get("project_id"),
            "project_code": agent_context.get("project_code"),
        }

        # Process through sub-agent
        # Different agents have different interfaces:
        # - project agent: process_message(user_message, state) -> dict with messages
        # - task_generator agent: run(project_id=...) -> dict with output
        try:
            if hasattr(agent, "process_message"):
                # Conversational agent (like project manager)
                result = agent.process_message(user_message, agent_state)
                response_messages = result.get("messages", [])
            else:
                # Task-based agent (like task generator)
                # Extract project_id from multiple sources in priority order
                project_id = agent_context.get("project_id")
                project_name = None

                # Priority 1: Check agent_context (set by previous interactions)
                if project_id:
                    print(f"🎯 [supervisor] Using project_id from context: {project_id}")

                # Priority 2: Look for project info in recent tool message results
                if not project_id:
                    for msg in reversed(state["messages"]):
                        if isinstance(msg, ToolMessage):
                            content = msg.content if hasattr(msg, "content") else ""
                            # Try to parse JSON from tool result
                            try:
                                import json
                                if isinstance(content, str) and content.strip().startswith("{"):
                                    data = json.loads(content)
                                    # Check for project data in tool result
                                    if "projects" in data and data["projects"]:
                                        project_id = data["projects"][0].get("id")
                                        project_name = data["projects"][0].get("name")
                                        print(f"🎯 [supervisor] Found project from tool result: {project_name} (ID: {project_id})")
                                        break
                                    elif "id" in data and "name" in data:
                                        project_id = data.get("id")
                                        project_name = data.get("name")
                                        print(f"🎯 [supervisor] Found project from tool result: {project_name} (ID: {project_id})")
                                        break
                            except (json.JSONDecodeError, TypeError):
                                pass

                # Priority 3: Search for project mentioned in conversation
                if not project_id:
                    from ai_agents.tools import SearchProjectsTool
                    search_tool = SearchProjectsTool()

                    # Extract project name from user message or history
                    # Look for patterns like "T-shirt order" or project mentions
                    search_terms = []

                    # Check user message
                    if user_message:
                        search_terms.append(user_message)

                    # Check recent messages for project references
                    for msg in reversed(history_messages[-10:]):  # Last 10 messages
                        content = msg.content if hasattr(msg, "content") else ""
                        # Look for project mentions
                        if any(kw in content.lower() for kw in ["project", "t-shirt", "order", "merchandise"]):
                            search_terms.append(content)

                    # Try searching with each term
                    for search_term in search_terms[:3]:  # Try first 3 terms
                        # Extract meaningful search text (remove common words)
                        clean_term = search_term.replace("create", "").replace("tasks", "").replace("generate", "").strip()[:100]
                        if len(clean_term) > 3:
                            print(f"🔍 [supervisor] Searching for project: {clean_term[:50]}...")
                            search_results = search_tool._run(clean_term)
                            if search_results and isinstance(search_results, dict):
                                projects = search_results.get("projects", [])
                                if projects:
                                    project_id = projects[0].get("id")
                                    project_name = projects[0].get("name")
                                    print(f"🎯 [supervisor] Found project: {project_name} (ID: {project_id})")
                                    break

                if not project_id:
                    return {
                        "messages": [AIMessage(content="I couldn't identify which project you're referring to. Could you please specify the project name or code?\n\nFor example:\n- \"Generate tasks for project T-shirt Order\"\n- \"Create tasks for project C001\"")],
                        "current_agent": "supervisor",
                    }

                # Run the task-based agent
                print(f"🚀 [supervisor] Invoking task_generator for project {project_id}...")
                result = agent.run(project_id=project_id)

                # Convert result to messages format
                if result.get("success"):
                    output = result.get("output", "Tasks have been created successfully.")
                    metrics = result.get("metrics", {})
                    tasks_created = metrics.get("tasks_created", 0)
                    response_content = f"{output}\n\n✅ Created {tasks_created} tasks for the project."
                else:
                    response_content = f"I encountered an issue while creating tasks: {result.get('error', 'Unknown error')}"

                return {
                    "messages": [AIMessage(content=response_content)],
                    "current_agent": agent_name,
                    "agent_context": {
                        "agent": agent_name,
                        "project_id": project_id,
                        "tasks_created": result.get("metrics", {}).get("tasks_created", 0),
                    },
                }

            # Get the last AI message as response (for process_message agents)
            response_content = ""
            for msg in reversed(response_messages):
                if isinstance(msg, AIMessage):
                    response_content = msg.content
                    break

            return {
                "messages": [AIMessage(content=response_content)],
                "current_agent": agent_name,
                "agent_context": {
                    "agent": agent_name,
                    "conversation_complete": result.get("conversation_complete", False),
                    "project_created": result.get("project_created", False),
                    "project_id": result.get("project_id"),
                    "project_code": result.get("project_code"),
                },
            }

        except Exception as e:
            return {
                "messages": [AIMessage(content=f"I encountered an issue: {str(e)}")],
                "current_agent": "supervisor",
            }

    def _get_sub_agent(self, agent_name: str) -> Any | None:
        """Get or create a sub-agent instance."""
        if agent_name in self._sub_agents:
            return self._sub_agents[agent_name]

        if agent_name not in AGENT_REGISTRY:
            return None

        # Lazy import and instantiate
        agent_info = AGENT_REGISTRY[agent_name]
        class_path = agent_info["class"]

        try:
            module_path, class_name = class_path.rsplit(".", 1)
            module = __import__(module_path, fromlist=[class_name])
            agent_class = getattr(module, class_name)
            self._sub_agents[agent_name] = agent_class()
            return self._sub_agents[agent_name]
        except Exception as e:
            print(f"Failed to load agent {agent_name}: {e}")
            return None

    # -------------------------------------------------------------------------
    # Consumer-Controlled Tool Loop API
    # -------------------------------------------------------------------------

    def get_llm_decision(self, user_message: str, current_state: dict) -> dict:
        """
        Call LLM with tools bound but do NOT execute tools.

        Returns the LLM's decision (text response, tool calls, or route)
        without auto-executing anything. The consumer controls what happens next.

        Args:
            user_message: The user's input
            current_state: Current conversation state (messages, user_id, etc.)

        Returns:
            {
                "response_type": "text" | "tool_calls" | "route",
                "ai_message": AIMessage,  # The raw LLM response
                "tool_calls": [...],      # List of tool call dicts (if any)
                "route_to": str | None,   # Agent name if routing
                "state": {...},           # Updated state with new message appended
            }
        """
        messages = list(current_state.get("messages", []))
        messages.append(HumanMessage(content=user_message))

        # Add system prompt if not present
        if not messages or not isinstance(messages[0], SystemMessage):
            messages.insert(0, SystemMessage(content=self._get_system_prompt()))

        # Limit message history to prevent token overflow
        if len(messages) > 21:
            system_msg = messages[0] if isinstance(messages[0], SystemMessage) else None
            recent_messages = messages[-20:]
            if system_msg:
                messages = [system_msg] + recent_messages
            else:
                messages = recent_messages

        # Sanitize messages
        messages = self._sanitize_messages(messages)

        # Call LLM with tools bound (but don't execute)
        llm_with_tools = self.llm.bind_tools(self.tools)
        ai_message = llm_with_tools.invoke(messages)

        # Determine response type
        content = ai_message.content if hasattr(ai_message, "content") else ""
        route_to = self._extract_route(content)
        tool_calls = ai_message.tool_calls if hasattr(ai_message, "tool_calls") else []

        if route_to:
            response_type = "route"
        elif tool_calls:
            response_type = "tool_calls"
        else:
            response_type = "text"

        # Build updated state (messages now include HumanMessage + AIMessage)
        messages.append(ai_message)
        updated_state = {
            **current_state,
            "messages": messages,
        }

        return {
            "response_type": response_type,
            "ai_message": ai_message,
            "tool_calls": tool_calls or [],
            "route_to": route_to,
            "state": updated_state,
        }

    def continue_with_tool_results(self, tool_results: list[ToolMessage], current_state: dict) -> dict:
        """
        Inject ToolMessage objects into state and call LLM again.

        Used after the consumer has executed tools (auto or after approval).
        The LLM sees the results and decides what to do next.

        Args:
            tool_results: List of ToolMessage objects with results
            current_state: Current state (must include the AIMessage with tool_calls)

        Returns:
            Same format as get_llm_decision()
        """
        messages = list(current_state.get("messages", []))

        # Append tool results
        messages.extend(tool_results)

        # Add system prompt if not present
        if not messages or not isinstance(messages[0], SystemMessage):
            messages.insert(0, SystemMessage(content=self._get_system_prompt()))

        # Limit history
        if len(messages) > 31:
            system_msg = messages[0] if isinstance(messages[0], SystemMessage) else None
            recent_messages = messages[-30:]
            if system_msg:
                messages = [system_msg] + recent_messages
            else:
                messages = recent_messages

        # Sanitize
        messages = self._sanitize_messages(messages)

        # Call LLM again
        llm_with_tools = self.llm.bind_tools(self.tools)
        ai_message = llm_with_tools.invoke(messages)

        content = ai_message.content if hasattr(ai_message, "content") else ""
        route_to = self._extract_route(content)
        tool_calls = ai_message.tool_calls if hasattr(ai_message, "tool_calls") else []

        if route_to:
            response_type = "route"
        elif tool_calls:
            response_type = "tool_calls"
        else:
            response_type = "text"

        messages.append(ai_message)
        updated_state = {
            **current_state,
            "messages": messages,
        }

        return {
            "response_type": response_type,
            "ai_message": ai_message,
            "tool_calls": tool_calls or [],
            "route_to": route_to,
            "state": updated_state,
        }

    def get_tool_by_name(self, name: str) -> BaseTool | None:
        """
        Look up a tool instance by name.

        Args:
            name: Tool name (e.g., "create_task", "search_projects")

        Returns:
            BaseTool instance or None if not found
        """
        for tool in self.tools:
            if tool.name == name:
                return tool
        return None

    # -------------------------------------------------------------------------
    # Public API
    # -------------------------------------------------------------------------

    def process_message(self, user_message: str, current_state: dict) -> dict:
        """
        Process a user message.

        Args:
            user_message: The user's input
            current_state: Current conversation state

        Returns:
            Updated state with response
        """
        messages = list(current_state.get("messages", []))
        messages.append(HumanMessage(content=user_message))

        state = SupervisorState(
            messages=messages,
            user_id=current_state.get("user_id"),
            user_name=current_state.get("user_name"),
            session_id=current_state.get("session_id"),
            current_agent=current_state.get("current_agent", "supervisor"),
            agent_context=current_state.get("agent_context", {}),
        )

        result = self.graph.invoke(
            state,
            config={"recursion_limit": 25},  # Allow more tool calls for complex queries
        )

        return result

    def generate_greeting(self) -> str:
        """Generate initial greeting message."""
        return (
            "Hi there! I'm **Scout**, your personal business assistant.\n\n"
            "I'm here to help you manage your entire business workflow - from projects and tasks "
            "to clients and orders. Just tell me what you need, and I'll take care of it!\n\n"
            "Here are some things I can help you with:\n"
            "- **Projects** - Create, search, and manage project requests\n"
            "- **Tasks** - Create tasks, update status, generate task breakdowns\n"
            "- **Clients** - Look up client info, update details, view history\n"
            "- **Orders** - Create orders, track status, manage order items\n\n"
            "How can I help you today?"
        )

    async def aprocess_message(self, user_message: str, current_state: dict) -> dict:
        """Async version of process_message."""
        # For now, just wrap sync version
        # Can be optimized later with async graph
        return self.process_message(user_message, current_state)
