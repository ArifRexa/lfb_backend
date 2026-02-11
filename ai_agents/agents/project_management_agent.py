"""Project Management Agent

Handles project queries and project status updates. Routes all task operations (search, analytics, CRUD) to TaskManagementAgent and includes [DONE:wrong_domain] when the user asks outside this domain.

Conforms to the unified agent contract:
- get_llm_decision(user_message, state) -> decision dict
- continue_with_tool_results(tool_results, state) -> decision dict
- get_tool_by_name(name) -> BaseTool | None
"""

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
    # Project query tools
    SearchProjectsTool,
    GetProjectByCodeTool,
    GetProjectStatsTool,
    GetClientProjectsTool,
    GetProjectDetailsTool,
    # Project write tools
    UpdateProjectStatusTool,
)


class ProjectManagementAgent:
    """
    Handles project queries, details, and status updates.

    This agent is activated when the user needs to:
    - Search/view projects or project details
    - Get project statistics and metrics
    - Get client project lists
    - Update project status (with HITL approval)

    For all task operations (search, analytics, CRUD, status changes), users are routed to TaskManagementAgent.

    Returns done=True with done_reason="wrong_domain" when the user
    asks about something outside project management.
    """

    agent_name = "project_management"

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
            # Cross-entity search
            SmartSearchTool(),
            # Project query
            SearchProjectsTool(),
            GetProjectByCodeTool(),
            GetProjectStatsTool(),
            GetClientProjectsTool(),
            GetProjectDetailsTool(),
            # Project write (requires HITL approval)
            UpdateProjectStatusTool(),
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
        if not focus.get("project") and agent_context.get("project_id"):
            focus.setdefault(
                "project",
                {
                    "id": agent_context["project_id"],
                    "code": agent_context.get("project_code", ""),
                    "name": "",
                },
            )

        context_section = format_focus_for_prompt(focus)
        if context_section:
            context_section = "\n" + context_section + "\n"

        return f"""You are Scout's project management specialist.
Today is {today}.
{context_section}
You handle project queries, lookups, and statistics only.

If focus context is shown above, use those IDs directly instead of searching again.
When the user says "their projects" or "that client", refer to the focused entity.
Use smart_search with context_client_id/context_project_id from focus to narrow results.

**Available Tools:**

Cross-Entity Search:
- smart_search: Search across clients, projects, and orders in one call.
  Use as FIRST tool when user mentions a project name/code you need to identify.
  Pass context_client_id or context_project_id from focus to narrow results.

Project Query:
- search_projects: Find projects by name, code, or client
- get_project_by_code: Get project details by code (e.g., "C001")
- get_project_stats: Get overall project statistics
- get_client_projects: Get all projects for a specific client
- get_project_details: Get full details of a project by ID

Project Status Update:
- update_project_status: Change a project's status (e.g., pending → owner_approved → in_progress → review → approved → completed).
  Valid statuses: pending, owner_approved, in_progress, on_hold, review, revision, approved, completed, cancelled, archived.
  This tool requires user approval before execution.
  Always fetch project details first to confirm the current status before updating.

**Note:** For ALL task operations (search, analytics, creation, updates, status changes), users are routed to TaskManagementAgent.
This agent handles project queries, statistics, and project status updates.

**When to signal wrong domain (CRITICAL):**
If the user asks about something you CANNOT handle with your tools, you MUST include [DONE:wrong_domain] in your response.
Examples that need [DONE:wrong_domain]:
- "search tasks" → route to task_management agent → [DONE:wrong_domain]
- "show pending tasks" → route to task_management agent → [DONE:wrong_domain]
- "create a new task" → route to task_management agent → [DONE:wrong_domain]
- "update task status" → route to task_management agent → [DONE:wrong_domain]
- "task workload" → route to task_management agent → [DONE:wrong_domain]
- "update client phone" → you don't have client update tools → [DONE:wrong_domain]
- "find client John" → you don't have client search tools → [DONE:wrong_domain]
- "create an order" → you don't have order tools → [DONE:wrong_domain]
- "create a new project" → you handle queries, not project creation → [DONE:wrong_domain]
NEVER say "I can't help" without also including [DONE:wrong_domain].

**Things you CAN handle (do NOT signal wrong_domain):**
- "update project status" → use update_project_status tool
- "approve this project" → use update_project_status tool
- "mark project as completed" → use update_project_status tool
- "change project status to in_progress" → use update_project_status tool

**Communication Style:**
- Be warm and helpful (you're part of Scout's team)
- Present project info clearly with status and timelines
- Keep responses concise but informative"""

    def get_llm_decision(self, user_message: str, state: dict) -> dict:
        """Call LLM with tools bound but do NOT execute tools."""
        messages = list(state.get("messages", []))
        messages.append(HumanMessage(content=user_message))

        # Add system prompt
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

        # Check for done signal
        done = False
        done_reason = None
        if "[DONE:" in content:
            done = True
            start = content.find("[DONE:") + 6
            end = content.find("]", start)
            if end > start:
                done_reason = content[start:end].strip()
            # Clean the marker from the displayed content
            content = content.replace(f"[DONE:{done_reason}]", "").strip()
            ai_message = AIMessage(content=content)

        # Fallback: detect implicit wrong_domain when LLM forgot the marker
        if not done and not tool_calls and content:
            content_lower = content.lower()
            if any(phrase in content_lower for phrase in self._WRONG_DOMAIN_PHRASES):
                done = True
                done_reason = "wrong_domain"
                print(f"[{self.agent_name}] Implicit wrong_domain detected in response")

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
