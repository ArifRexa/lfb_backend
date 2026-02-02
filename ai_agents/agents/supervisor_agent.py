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
)
from langchain.tools import BaseTool
from langgraph.graph import StateGraph, END, MessagesState
from langgraph.prebuilt import ToolNode

from ai_agents.tools import (
    SearchProjectsTool,
    GetProjectByCodeTool,
    GetProjectStatsTool,
    GetClientProjectsTool,
    GetProjectDetailsTool,
    SearchTasksTool,
    GetTasksByProjectTool,
    GetTaskStatsTool,
    GetPendingTasksTool,
    GetOverdueTasksTool,
    GetTaskDetailsTool,
)


# -----------------------------------------------------------------------------
# Agent Registry - Add new agents here
# -----------------------------------------------------------------------------

AGENT_REGISTRY = {
    "project": {
        "name": "project",
        "class": "ai_agents.agents.professional_project_manager.ProfessionalProjectManagerAgent",
        "description": "Create new project requests",
        "keywords": ["project", "request", "create", "new order", "need", "want"],
    },
    "task_generator": {
        "name": "task_generator",
        "class": "ai_agents.agents.project_task_generator_agent.ProjectTaskGeneratorAgent",
        "description": "Generate task breakdown for a project",
        "keywords": ["task", "tasks", "breakdown", "generate tasks", "subtask"],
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
        """Return tools for project and task queries."""
        return [
            SearchProjectsTool(),
            GetProjectByCodeTool(),
            GetProjectStatsTool(),
            GetClientProjectsTool(),
            GetProjectDetailsTool(),
            SearchTasksTool(),
            GetTasksByProjectTool(),
            GetTaskStatsTool(),
            GetPendingTasksTool(),
            GetOverdueTasksTool(),
            GetTaskDetailsTool(),
        ]

    def _get_system_prompt(self) -> str:
        """System prompt for routing decisions."""
        today = date.today().strftime("%B %d, %Y")

        agent_list = "\n".join(
            f"- **{info['name']}**: {info['description']}"
            for info in AGENT_REGISTRY.values()
        )

        return f"""You are a helpful business assistant for a project management system.
Today is {today}.

Your role is to:
1. Understand what the user needs
2. Route them to the right specialized agent OR help them directly using tools
3. Be friendly and professional

Available specialized agents:
{agent_list}

**AVAILABLE TOOLS for answering project/task questions:**
- search_projects: Find projects by name, code, or client
- get_project_by_code: Get project details by code (e.g., "C001")
- get_project_stats: Get overall project statistics
- get_client_projects: Get all projects for a specific client
- get_project_details: Get full details of a project by ID
- search_tasks: Find tasks by name or project
- get_tasks_by_project: Get all tasks for a specific project
- get_task_stats: Get task statistics
- get_pending_tasks: Get tasks needing attention
- get_overdue_tasks: Get overdue tasks
- get_task_details: Get full details of a specific task

ROUTING RULES:
- If user wants to CREATE a new project/order/request → route to "project" agent
- If user asks to GENERATE TASKS for an existing project → route to "task_generator" agent
- If user asks about existing projects or tasks (status, details, search) → USE TOOLS to answer
- For general questions, greetings → respond directly

RESPONSE FORMAT:
- If routing to an agent, respond with ONLY: [ROUTE:agent_name]
  Example: [ROUTE:project]
- If using tools for queries, call the appropriate tool and summarize results helpfully
- If handling directly, just respond naturally

**IMPORTANT**: When user asks about a specific project or task, USE THE TOOLS to look it up!
Examples:
- "What's the status of project X?" → use search_projects or get_project_by_code
- "Show me tasks for project Y" → use get_tasks_by_project
- "What projects are running?" → use get_project_stats or search_projects
- "Find tasks that are overdue" → use get_overdue_tasks

Keep responses concise and helpful."""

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

        # Bind tools to LLM
        llm_with_tools = self.llm.bind_tools(self.tools)
        response = llm_with_tools.invoke(messages)

        # Check if routing to sub-agent
        content = response.content if hasattr(response, "content") else ""
        route_to = self._extract_route(content)

        return {
            "messages": [response],
            "current_agent": route_to or "supervisor",
        }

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

        # Check if the last message has tool calls
        if messages:
            last_message = messages[-1]
            if hasattr(last_message, "tool_calls") and last_message.tool_calls:
                return "tools"

        # Check if routing to sub-agent
        if current != "supervisor" and current in AGENT_REGISTRY:
            return "sub_agent"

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
        try:
            result = agent.process_message(user_message, agent_state)
            response_messages = result.get("messages", [])

            # Get the last AI message as response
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
            config={"recursion_limit": 10},  # Prevent infinite loops
        )

        return result

    def generate_greeting(self) -> str:
        """Generate initial greeting message."""
        return (
            "Hello! I'm your business assistant. I can help you with:\n\n"
            "**Project Management:**\n"
            "- Create a project - Start a new project request\n"
            "- Search projects - Find projects by name, code, or client\n"
            "- Project details - Get status and information about any project\n"
            "- Project stats - View overall project statistics\n\n"
            "**Task Management:**\n"
            "- Generate tasks - Break down a project into tasks\n"
            "- Search tasks - Find tasks by project or name\n"
            "- Task status - View pending, overdue, or blocked tasks\n"
            "- Task details - Get information about specific tasks\n\n"
            "What would you like to do?"
        )

    async def aprocess_message(self, user_message: str, current_state: dict) -> dict:
        """Async version of process_message."""
        # For now, just wrap sync version
        # Can be optimized later with async graph
        return self.process_message(user_message, current_state)
