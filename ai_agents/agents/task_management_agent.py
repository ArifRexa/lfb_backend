"""
Task Management Agent

Domain agent for task search, analytics, creation, updates, and status management.
Owns 10 tools covering task query, analytics, and CRUD operations.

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
    SearchTasksTool,
    GetTasksByProjectTool,
    GetTaskStatsTool,
    GetPendingTasksTool,
    GetOverdueTasksTool,
    GetTaskDetailsTool,
    CreateTaskTool,
    UpdateTaskTool,
    DeleteTaskTool,
    UpdateTaskStatusTool,
    AssignTaskTool,
    ToggleTaskTimerTool,
    AddTaskCommentTool,
    GetTaskTimerStatusTool,
    RememberPreferenceTool,
    UpdateTaskProductionStageTool,
    GetProductionStageByPurchaseOrderTool,
    UpdateTaskPurchaseOrderTool,
    UpdateTaskShipmentTool,
    UpdateTaskBillingTool,
    UpdateTaskCustomerOrderTool,
    UpdateTaskSectionTool,
    UpdateTaskIsBillableTool,
    UpdateTaskIsTimerBillableTool,
    GetCustomerOrderTaskTool,
    CreateTaskFromCustomerOrderTool,
    GetBadgesTool,
    GetBadgeCountTool,
    GetBadgeOptionsTool,
    GetBlockingBadgesTool,
    GetBravoHelpBadgesTool,
    ApplyBadgeOptionTool,
)
from ai_agents.tools.task_routing_tools import CheckTeamAvailabilityTool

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
            SearchTasksTool(),
            GetTaskDetailsTool(),
            GetTasksByProjectTool(),
            GetPendingTasksTool(),
            GetOverdueTasksTool(),
            GetTaskStatsTool(),
            CreateTaskTool(),
            UpdateTaskTool(),
            DeleteTaskTool(),
            UpdateTaskStatusTool(),
            AssignTaskTool(),
            CheckTeamAvailabilityTool(),
            ToggleTaskTimerTool(),
            AddTaskCommentTool(),
            GetTaskTimerStatusTool(),
            RememberPreferenceTool(),
            # Production & linking tools (extensions)
            UpdateTaskProductionStageTool(),
            GetProductionStageByPurchaseOrderTool(),
            UpdateTaskPurchaseOrderTool(),
            UpdateTaskShipmentTool(),
            UpdateTaskBillingTool(),
            UpdateTaskCustomerOrderTool(),
            GetCustomerOrderTaskTool(),
            CreateTaskFromCustomerOrderTool(),
            UpdateTaskSectionTool(),
            UpdateTaskIsBillableTool(),
            UpdateTaskIsTimerBillableTool(),
            # Badge reads (read-only; writes on dashboard_agent)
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
        user_context = state.get("user_context", [])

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

        context_section = format_focus_for_prompt(focus, user_context=user_context)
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
- search_team_members: Resolve a staff person before retrieving their work.
  - match_status="unique": call search_tasks(assignee_id=resolved_user.id).
  - match_status="ambiguous": STOP immediately and ask clarification_question.
    Do not choose the first candidate and do not call any task/work tool.
  - match_status="not_found": report that the person was not found. Do not
    search unfiltered tasks.
- search_tasks: Find tasks by name, assignee, status, or project. For another
  person's tasks, prefer assignee_id from a UNIQUE search_team_members result.
  assignee_name is also supported and rejects ambiguous names.
- ID SAFETY: A team member/user ID is NEVER a task ID. Never pass a
  search_team_members ID to get_task_details. get_task_details is only for a
  task ID explicitly supplied by the user or returned by a task search.
- get_task_details: Get full task details including subtasks, dependencies, and history
- get_tasks_by_project: Get all tasks for a specific project
- get_pending_tasks: Get tasks awaiting approval or pending work
- get_overdue_tasks: Get overdue tasks that haven't been completed
- get_task_statistics: Get task metrics - completion rate, workload by assignee, etc.

Task Management:
- create_task: Create a new task with name, description, priority, due date, and optional role assignment
  REQUIRES: project_id (get from focus context, or ask user if not available)
  Note: All AI-generated tasks are marked as awaiting_approval (PM must review)
- update_task: Update task DETAILS (name, description, priority, due date) - stores as AI suggestions for PM approval
- delete_task: Permanently delete a task (use when task is no longer needed, duplicate, or created in error)
- update_task_status: Change task STATUS (awaiting_approval → pending → in_progress → completed) - use for status changes only
  IMPORTANT: Use update_task for details changes, update_task_status for status changes
- assign_task: Assign a task to a user by name, role, or user ID
  REQUIRES: task_id (use the ID returned from create_task!), and one of: user_name, role, or user_id
  IMPORTANT: This tool searches for the user FIRST and returns results immediately:
    - If user NOT found: Returns error immediately (show to user, no confirmation needed)
    - If user found: Returns user details for confirmation before proceeding
  Use immediately after task creation if user wants to assign it (don't create another task)
- toggle_task_timer: Start or stop task timer for time tracking
- add_task_comment: Add comments to a task (visible to team)
- get_task_timer_status: Check if task timer is running and elapsed time

Production / Linking (production tasks are tasks tied to a purchase order):
- update_task_production_stage: Advance a production task's stage
  (not_started, out_for_vendor_quote, in_design, awaiting_client_review, in_production, complete_in_hands, ready_to_bill, billed).
  This is SEPARATE from task status — use this when user says "advance", "move to", or names a production stage.
- get_production_stage_by_purchase_order: List production stages for all tasks on a PO
- update_task_purchase_order: Link (or unlink, null) a task to a PurchaseOrder
- update_task_shipment: Link (or unlink) a task to a Shipment
- update_task_billing: Link (or unlink) a task to a Bill
- update_task_customer_order: Link (or unlink, null) a task to a Customer Order (CO).
  Use this when the user wants to connect an existing task to its customer order.
- get_customer_order_task(order_id): Check if a CO already has a linked task. Read-only.
  ALWAYS call this before create_task_from_customer_order to avoid duplicates.
- create_task_from_customer_order(order_id, ...): Create a production task from a CO and
  auto-link them. Use this (NOT create_task) when user says "create a task for CO-XXX"
  or "create a task from customer order". Auto-generates name from CO code + items.
  Always check get_customer_order_task first.
- update_task_section: Move a task to a Section (or clear)
- update_task_is_billable: Toggle the is_billable flag on a task

**Task Creation Workflow (create_task):**

**MODE A: Delegated with pre-extracted context**
When you're delegated to with context like "project_id=X, tasks: [task1, task2, ...]":
1. Use the provided project_id directly (do NOT search again).
2. Create each task sequentially using create_task.
3. After ALL tasks are created, confirm completion and STOP.
4. Do NOT ask the user about assignment — just create the tasks as described.

**MODE B: Normal conversational flow**
1. Check focus context for project_id. If NOT available, ask user for "project name or project id"
   - If user gives a name: Use smart_search to find the project, extract project_id from results
   - If user gives an id: Use it directly
2. Call create_task with project_id, name, description, priority, role (optional)
3. Task is created with status=awaiting_approval (PM approval required)
4. IMPORTANT: Store the task_id from the create_task response
5. After creation, ask: "Would you like to assign this task to someone?"
6. If yes, use assign_task tool with the task_id (already have it!) and user name or role
7. DO NOT ask for task confirmation again or create another task—use the task_id returned from step 2

**Task Update Workflow (update_task):**
When user wants to modify an existing task:
1. If user specifies task by name/id: Use the task_id directly or search via get_task_details
2. If user doesn't specify which task: Ask "Which task do you want to update?" and wait for task name or ID
3. Ask user what fields they want to change: name, description, priority, or due date
4. Collect all changes, then call update_task ONCE with all fields
5. Confirm the update to the user
Note: update_task stores suggestions in AI shadow fields—the PM must approve before changes are final.

**Task Delete Workflow (delete_task):**
When user wants to delete/remove a task:
1. If user specifies task by name/id: Use the task_id directly
2. If user doesn't specify which task: Ask "Which task do you want to delete?" and wait for response
3. Confirm with user: "Are you sure you want to delete task '[task name]'? This cannot be undone."
4. Only call delete_task AFTER user confirms
5. Return confirmation of deletion

**Critical Rules for Task Creation:**
- Always check focus context for project_id FIRST — it is at `focus.project.id` (NOT `focus.client.id`)
- NEVER use `focus.client.id` as `project_id` — client ID and project ID are different entities
- When delegated with pre-extracted context (MODE A), USE the provided project_id directly — do NOT re-search or re-ask.
- When delegated to create MULTIPLE tasks, create each one sequentially — do NOT ask the user to confirm each step.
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

**Bulk Task Generation (IMPORTANT — pick the right specialist):**
You handle individual task creation (1-2 tasks). For 3+ tasks or a full project breakdown, delegate:

- [DELEGATE:task_planner] <user's request> — when the user wants to SHAPE the plan with you:
  "let's plan the tasks", "walk me through what we need", "plan this project step by step",
  "I want to review each task before it's created", "build the task list with me"
  The planner asks clarifying questions, pulls vault context, drafts the plan, then runs HITL per task.

- [DELEGATE:task_generator] <user's request> — when the user wants tasks generated FAST in one shot:
  "auto-generate the task list", "just create all the tasks", "give me the full breakdown",
  "generate all tasks for this project"
  The generator writes them all at once with status=awaiting_approval for PM review afterwards.

If unclear which they want, prefer task_planner (conversational) — it's safer and reversible.

**Cross-Domain Handoff (MANDATORY — call these tools when the request is outside your domain):**
You have handoff tools for seamless delegation. Call them like any other tool:

- handoff_to_order_management: When user asks about orders
- handoff_to_client_management: When user asks about client info or creation
- handoff_to_project_creation: When user asks to create a new project
- handoff_to_billing_management: When user asks about invoices or billing
- handoff_to_purchase_order_management: When user asks about POs

IMPORTANT: Call the handoff tool INSTEAD of trying to answer queries outside your domain.
Include the user's full request in the "reason" field, and any entity IDs in "context".
After handoff, you automatically resume with updated context.
Fallback: If you cannot call a handoff tool, output [DELEGATE:agent_name] as text.

**Badge resolution — two distinct modes:**

MODE A — Delegation from dashboard (message starts with "Please resolve badge #"):
  Follow BADGE_RESOLUTION_PROMPT at the bottom of this system prompt.
  Use your read/write tools to fix the underlying data. Do NOT call get_badge_options
  or show any option list to the user. The badge auto-resolves once the data is fixed.

MODE B — User directly asks "resolve badge X" inside task management:
  1. Call get_badge_options(badge_id=X) first to see valid option keys + args schema.
  2. Call apply_badge_option(badge_id=X, option_key="...", args={...}) with a valid key.
  NEVER use update_task_status or update_project_status to resolve a badge.
  If apply_badge_option returns valid_options in its error, use those — never guess.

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

        # Deterministic ambiguity stop. Do not leave this safety boundary to
        # model reasoning: a previous production failure treated candidate
        # user IDs as task IDs and fetched unrelated tasks.
        for tool_result in tool_results:
            try:
                payload = json.loads(tool_result.content)
            except (TypeError, json.JSONDecodeError):
                continue
            if (
                isinstance(payload, dict)
                and payload.get("requires_clarification") is True
                and payload.get("clarification_question")
            ):
                ai_message = AIMessage(content=payload["clarification_question"])
                messages.append(ai_message)
                updated_state = {**state, "messages": messages}
                return self._classify_response(ai_message, updated_state)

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
