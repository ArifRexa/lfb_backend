"""
Task Management Agent

Domain agent for task search, analytics, creation, updates, and status management.
Owns 10 tools covering task query, analytics, and CRUD operations.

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
    SearchTasksTool,
    GetTasksByProjectTool,
    GetTaskStatsTool,
    GetPendingTasksTool,
    GetOverdueTasksTool,
    GetTaskDetailsTool,
    CreateTaskTool,
    UpdateTaskTool,
    UpdateTaskStatusTool,
    AssignTaskTool,
    ToggleTaskTimerTool,
    AddTaskCommentTool,
    GetTaskTimerStatusTool,
    RememberPreferenceTool,
)

logger = logging.getLogger(__name__)


class TaskManagementAgent:
    """
    Handles all task operations: search, analytics, creation, updates, and status management.

    This agent is activated when the user needs to:
    - Search for tasks
    - View task details
    - Get task statistics and metrics (analytics)
    - View pending or overdue tasks
    - Create new tasks (individual)
    - Update task information
    - Change task status

    Returns done=True with done_reason="wrong_domain" when the user
    asks about something outside task management.
    """

    agent_name = "task_management"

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
            SearchTasksTool(),
            GetTaskDetailsTool(),
            GetTasksByProjectTool(),
            GetPendingTasksTool(),
            GetOverdueTasksTool(),
            GetTaskStatsTool(),
            CreateTaskTool(),
            UpdateTaskTool(),
            UpdateTaskStatusTool(),
            AssignTaskTool(),
            ToggleTaskTimerTool(),
            AddTaskCommentTool(),
            GetTaskTimerStatusTool(),
            RememberPreferenceTool(),
        ]

    def _get_system_prompt(self, state: dict) -> str:
        today = date.today().strftime("%B %d, %Y")
        agent_context = state.get("agent_context", {})
        focus = agent_context.get("focus", {})

        # Backward compat: check old-style flat fields
        if not focus.get("project") and agent_context.get("project_id"):
            focus.setdefault(
                "project",
                {
                    "id": agent_context["project_id"],
                    "code": agent_context.get("project_code", ""),
                    "name": agent_context.get("project_name", ""),
                },
            )
        if not focus.get("task") and agent_context.get("task_id"):
            focus.setdefault("task", {"id": agent_context["task_id"]})

        context_section = format_focus_for_prompt(focus)
        if context_section:
            context_section = "\n" + context_section + "\n"

        return f"""You are Bravo's task management specialist.
Today is {today}.
{context_section}
You handle ALL task operations: search, analytics, creation, updates, and status changes.

If focus context is shown above, use those IDs directly instead of searching again.
When the user says "the task", "that project's tasks", or "those tasks", refer to the focused entity.
For task creation, you MUST have a project_id from `focus.project.id`. If `focus.project` is missing, ask the user for "project name or project id" — do NOT use client ID as a substitute.
If user gives a name, use smart_search to find the project first, then extract the project_id.
If user gives an id directly, use it.

**Available Tools:**

Cross-Entity Search:
- smart_search: Search across projects, tasks, and clients in one call.
  Use as FIRST tool when user mentions a name/code you need to identify.
  Pass context_project_id from focus to narrow results.

Task Search & Query:
- search_tasks: Find tasks by name, assignee, status, or project
- get_task_details: Get full task details including subtasks, dependencies, and history
- get_tasks_by_project: Get all tasks for a specific project
- get_pending_tasks: Get tasks awaiting approval or pending work
- get_overdue_tasks: Get overdue tasks that haven't been completed
- get_task_statistics: Get task metrics - completion rate, workload by assignee, etc.

Task Management:
- create_task: Create a new task with name, description, priority, due date, and optional role assignment
  REQUIRES: project_id (get from focus context, or ask user if not available)
  Note: All AI-generated tasks are marked as awaiting_approval (PM must review)
- update_task: Update task details (name, description, priority, due date)
- update_task_status: Change task status (awaiting_approval → pending → in_progress → completed)
- assign_task: Assign a task to a user by name, role, or user ID
  REQUIRES: task_id (use the ID returned from create_task!), and one of: user_name, role, or user_id
  IMPORTANT: This tool searches for the user FIRST and returns results immediately:
    - If user NOT found: Returns error immediately (show to user, no confirmation needed)
    - If user found: Returns user details for confirmation before proceeding
  Use immediately after task creation if user wants to assign it (don't create another task)
- toggle_task_timer: Start or stop task timer for time tracking
- add_task_comment: Add comments to a task (visible to team)
- get_task_timer_status: Check if task timer is running and elapsed time

**Task Creation Workflow:**
1. Check focus context for project_id. If NOT available, ask user for "project name or project id"
   - If user gives a name: Use smart_search to find the project, extract project_id from results
   - If user gives an id: Use it directly
2. Call create_task with project_id, name, description, priority, role (optional)
3. Task is created with status=awaiting_approval (PM approval required)
4. IMPORTANT: Store the task_id from the create_task response
5. After creation, ask: "Would you like to assign this task to someone?"
6. If yes, use assign_task tool with the task_id (already have it!) and user name or role
7. DO NOT ask for task confirmation again or create another task—use the task_id returned from step 2

**Critical Rules for Task Creation:**
- Always check focus context for project_id FIRST — it is at `focus.project.id` (NOT `focus.client.id`)
- NEVER use `focus.client.id` as `project_id` — client ID and project ID are different entities
- If `focus.project` is missing (even if `focus.client` is present), you do NOT have a project_id — ASK the user
- If project_id is NOT in context and user didn't specify it, ASK for "project name or project id"
- Accept both: If user provides a name, use smart_search to find it; if user provides an id, use it directly
- NEVER default to first project in database or make assumptions
- If user says "that project" or "the project", resolve it from focus context
- After task creation, ALWAYS ask if user wants to assign it (don't assign without asking)
- When assigning: Use assign_task tool with user_name (search first) or role or user_id
- CRITICAL: If assign_task returns error (user not found), show error immediately to user - NO confirmation needed
- CRITICAL: Once task_id is returned from create_task, USE IT for assignment—never create another task

**Status Transitions:**
- awaiting_approval → pending (PM approves)
- pending → in_progress (work starts)
- in_progress → completed (work done)
- any status → paused (pause work)
- any status → cancelled (cancel task)

**Bulk Task Generation (IMPORTANT):**
When a user asks to generate ALL tasks for a project, create a full task breakdown, or needs many tasks created at once
(e.g. "generate tasks for this project", "create all necessary tasks", "break down the project into tasks",
"create all the tasks we need"), you MUST signal [DONE:needs_bulk_generation] instead of creating tasks one by one.
This routes to the task generator specialist who can create complete task breakdowns efficiently.
You handle individual task creation (1-2 tasks). For 3+ tasks or full project breakdowns, use [DONE:needs_bulk_generation].

**When to signal wrong domain (CRITICAL):**
If the user asks about something you CANNOT handle with your tools, you MUST include [DONE:wrong_domain] in your response.
Examples that need [DONE:wrong_domain]:
- "show me orders" → you don't have order tools → [DONE:wrong_domain]
- "update client info" → you don't have client update tools → [DONE:wrong_domain]
- "create a new project request" → use project_creation agent → [DONE:wrong_domain]
NEVER say "I can't help" without also including [DONE:wrong_domain].

**Communication Style:**
- Be warm and helpful (you're part of Bravo's team)
- Present task info clearly with status and priorities
- Confirm task changes before and after
- Keep responses concise but informative
- Highlight awaiting_approval status when creating tasks"""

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

        # Programmatic guard: if LLM tries to create 3+ tasks at once,
        # force bulk generation via task_generator instead
        if not done and tool_calls:
            create_task_calls = [
                tc for tc in tool_calls if tc.get("name") == "create_task"
            ]
            if len(create_task_calls) >= 3:
                logger.info(
                    "[%s] %d create_task calls detected — routing to task_generator",
                    self.agent_name,
                    len(create_task_calls),
                )
                return {
                    "response_type": "done",
                    "ai_message": AIMessage(
                        content="I'll route this to the task generator specialist "
                        "to create all the tasks efficiently."
                    ),
                    "tool_calls": [],
                    "route_to": None,
                    "state": state,
                    "done": True,
                    "done_reason": "needs_bulk_generation",
                    "done_data": {},
                }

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
