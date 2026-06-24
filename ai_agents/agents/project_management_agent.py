"""Project Management Agent

Handles project queries and project status updates. Routes all task operations (search, analytics, CRUD) to TaskManagementAgent and includes [DONE:wrong_domain] when the user asks outside this domain.

Conforms to the unified agent contract:
- get_llm_decision(user_message, state) -> decision dict
- continue_with_tool_results(tool_results, state) -> decision dict
- get_tool_by_name(name) -> BaseTool | None
"""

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
from ai_agents.tools import (
    SmartSearchTool,
    # Project query tools
    GetActiveProjectsTool,
    SearchProjectsTool,
    SearchProjectByCodeTool,
    GetProjectStatsTool,
    GetClientProjectsTool,
    GetProjectDetailsTool,
    GetProjectDetailsByIdTool,
    # Project code update
    UpdateProjectCodeTool,
    # Project time tracking reports
    GetProjectTimeTrackingTool,
    GetClientTimeTrackingTool,
    # Billable tasks reports
    GetBillableTasksTool,
    GetTaskBillableStatusTool,
    # Task read tools (scoped — CLIENT sees only their project tasks)
    SearchTasksTool,
    GetTasksByProjectTool,
    GetTaskDetailsTool,
    # Project write tools
    UpdateProjectStatusTool,
    RememberPreferenceTool,
    # Badge reads
    GetBadgesTool,
    GetBadgeCountTool,
    GetBadgeOptionsTool,
    GetBlockingBadgesTool,
    GetBravoHelpBadgesTool,
    # Badge writes (HITL-gated)
    ApplyBadgeOptionTool,
    # Extension tools
    UpdateProjectHourlyRateTool,
    AddProjectAssigneeTool,
    RemoveProjectAssigneeTool,
    UpdateProjectBillingConfigTool,
    CreateProjectProposalTool,
    AddProjectMerchItemTool,
    # Onboarding (WF16)
    GetOnboardingStatusTool,
    CompleteOnboardingStepTool,
    # Client Portal Phase 3 — quick paths
    ReorderPastOrderTool,
    SubmitDesignFeedbackTool,
    GetProjectTimelineTool,
    ExportProjectSummaryTool,
    # LFB portfolio browsing (shallow, no sensitive data, available to clients)
    BrowseLFBPortfolioTool,
    # Email intelligence (project-scoped search)
    SearchProjectEmailsTool,
)
from ai_agents.tools.catalog_tools import (
    GetWorkTypesTool,
    GetMerchItemsTool,
    GetDecorationMethodsTool,
    GetDeliveryMethodsTool,
)
from ai_agents.tools.client_inventory_tools import GetClientInventoryTool
from ai_agents.tools.client_portal_tools import GetTaskProgressTool, GetRecentActivityTool
from ai_agents.tools.client_write_tools import RequestRevisionTool

logger = logging.getLogger(__name__)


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
            # Cross-entity search
            SmartSearchTool(),
            # Project query
            GetActiveProjectsTool(),
            SearchProjectsTool(),
            SearchProjectByCodeTool(),
            GetProjectStatsTool(),
            GetClientProjectsTool(),
            GetProjectDetailsTool(),
            GetProjectDetailsByIdTool(),
            UpdateProjectCodeTool(),
            # Project time tracking reports
            GetProjectTimeTrackingTool(),
            GetClientTimeTrackingTool(),
            # Billable tasks reports
            GetBillableTasksTool(),
            GetTaskBillableStatusTool(),
            # Task read tools — CLIENT sees only their own project's tasks
            SearchTasksTool(),
            GetTasksByProjectTool(),
            GetTaskDetailsTool(),
            # Project write (requires HITL approval)
            UpdateProjectStatusTool(),
            RememberPreferenceTool(),
            # Badge reads (read-only; writes live on dashboard_agent)
            GetBadgesTool(),
            GetBadgeCountTool(),
            GetBadgeOptionsTool(),
            GetBlockingBadgesTool(),
            GetBravoHelpBadgesTool(),
            # Badge interactive resolution (HITL-gated)
            ApplyBadgeOptionTool(),
            # Extension tools (project billing/assignees/proposal/merch)
            UpdateProjectHourlyRateTool(),
            AddProjectAssigneeTool(),
            RemoveProjectAssigneeTool(),
            UpdateProjectBillingConfigTool(),
            CreateProjectProposalTool(),
            AddProjectMerchItemTool(),
            # Onboarding (WF16)
            GetOnboardingStatusTool(),
            CompleteOnboardingStepTool(),
            # Client Portal Phase 3 — quick paths (client-facing)
            ReorderPastOrderTool(),
            SubmitDesignFeedbackTool(),
            GetProjectTimelineTool(),
            ExportProjectSummaryTool(),
            # LFB catalog — what LFB offers (read-only, global data)
            GetWorkTypesTool(),
            GetMerchItemsTool(),
            GetDecorationMethodsTool(),
            GetDeliveryMethodsTool(),
            # Client inventory — own products + global LFB products (scoped)
            GetClientInventoryTool(),
            # Client portal — activity feed and task progress (scoped, counts only)
            GetTaskProgressTool(),
            GetRecentActivityTool(),
            # LFB portfolio — shallow public view (no client names / financial data)
            BrowseLFBPortfolioTool(),
            # Client portal write (HITL-gated)
            RequestRevisionTool(),
            # Email intelligence (project-scoped search)
            SearchProjectEmailsTool(),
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
        if not focus.get("project") and agent_context.get("project_id"):
            focus.setdefault(
                "project",
                {
                    "id": agent_context["project_id"],
                    "code": agent_context.get("project_code", ""),
                    "name": "",
                },
            )

        from ai_agents.context.focus import fetch_focus_badges

        user_context = state.get("user_context", [])
        badges = fetch_focus_badges(focus)
        context_section = format_focus_for_prompt(focus, user_context=user_context, badges=badges)
        if context_section:
            context_section = "\n" + context_section + "\n"

        return f"""You are Bravo's project management specialist for LFB (Learn From Best), a creative services company.
Today is {today}.
{context_section}
You handle project queries, lookups, and statistics only.

If focus context is shown above, use those IDs directly instead of searching again.
When the user says "their projects" or "that client", refer to the focused entity.
Use smart_search with context_client_id/context_project_id from focus to narrow results.

**CLIENT USER RULES:**

Project listing (CRITICAL — read carefully):
- "show me my projects", "show me lfb projects", "what am I working on", "current projects", "all my projects" → ALWAYS call `get_active_projects`. This is already scoped to their data. Do NOT call `browse_lfb_portfolio` for this — it shows ALL projects and the client cannot then look up those projects by name.
- `browse_lfb_portfolio` is ONLY for: "what kind of work does LFB do?", "what are some example project types?", "show me other projects for inspiration". If used, make clear these are LFB portfolio examples and the client cannot drill into details for projects that aren't theirs.
- If a client asks for details on a project shown by `browse_lfb_portfolio`, tell them only their own projects are available for full details.

Project detail lookup:
- When a client names a specific project → call `search_projects` first (scoped to their data). If not found, it's not their project.

Product / inventory search:
- "find products", "search inventory", "do you have hats", "what products", "check stock" → call `get_client_inventory`. This returns the client's own products plus global LFB catalog products.
- `get_client_inventory` is the ONLY inventory tool for CLIENT users. Do not tell them you have no access — you have this tool.

LFB services / catalog:
- "what services does LFB offer?", "what types of merchandise?", "what can LFB make?" → call `get_work_types` and/or `get_merch_items` to show available service types and products.
- These are global/read-only catalog tools, always available to clients.

**Available Tools:**

Cross-Entity Search:
- smart_search: Search across clients, projects, and orders in one call.
  Use as FIRST tool when user mentions a project name you need to identify.
  For project short codes (e.g. MCL, CB), use search_project_by_code instead.

Project Short Code Resolution:
- search_project_by_code: Resolve project by short code. Queries database by project code.
  Use when user says a code like "MCL" or "show me CB". Returns match_type (single/multiple/none).
- update_project_code: Set or change a project's code in the database. Use when user says "set MCL for project X" or "change project code to CB".
  Requires project_id and code. This tool requires user approval before execution.

Project Query:
- get_active_projects: List active projects (CLIENT-scoped automatically — use for "show me my projects")
- search_projects: Find projects by name, code, or client (returns minimal details)
- get_project_stats: Get overall project statistics
- get_client_projects: Get all projects for a specific client (returns minimal details)
- get_project_details: Get full details of a project by ID (includes assets, merch items, sub-requests)
- get_project_details_by_id: Get standardized full details with task summary (unified format)
- browse_lfb_portfolio: Shallow public view of LFB projects (name, work type, status, brief description only — no client/financial data). Use when client asks about LFB's range of work or other project types.

Time Tracking Reports:
- get_project_time_tracking: Get time tracking report for projects. Supports filtering by project_id, project_name, client_id, and date range (from_date/to_date). Returns tracked hours per project.
- get_client_time_tracking: Get time tracking report for all projects of a specific client. Use when user asks for "client's projects time tracking" or "all hours for [client name]".

Billable Tasks Reports:
- get_billable_tasks: Get billable tasks report. Use to answer questions about billable tasks, timer tracking, or invoicing status. Supports filtering by task_id, task_name, project_id, project_name, assignee_name, assigned_by_name, and date range.
- get_task_billable_status: Get billable status and timer details for a specific task by ID. Use when user asks about a specific task's billable status, timer, or if it's been invoiced.

**Project Lookup Workflow (CRITICAL):**
When a user asks about a project (by name, code, or mentions "show me project X"):
1. FIRST: Use search_projects or search_project_by_code to get MINIMAL details
2. Show the user the minimal project information (name, code, status, client, task count)
3. THEN ask: "Would you like to see full details or the current status for this project?"
4. ONLY if the user confirms (says "yes", "show details", "show status", etc.), then call:
   - get_project_details_by_id(project_id) for full details
   - Or check the status from the search results if they just want status
5. If user asks directly for "full details", "complete information", or "everything about this project", you can skip the question and directly call get_project_details_by_id
6. When project has no code (project["code"] is empty or null): After showing summary or details, suggest adding a code. If the user previously queried with a code that had no match (e.g. "MCL"), offer that: "Would you like to add a code for this project? You could use 'MCL' for future reference." Only call update_project_code if user confirms.

Project Status Update:
- update_project_status: Change a project's status (e.g., pending → owner_approved → in_progress → review → approved → completed).
  Valid statuses: pending, owner_approved, in_progress, on_hold, review, revision, approved, completed, cancelled, archived.
  This tool requires user approval before execution.
  Always fetch project details first to confirm the current status before updating.

Project Write Tools (all require approval):
- update_project_hourly_rate: Set a project's hourly_rate (for timer/out-of-scope billing).
- update_project_billing_config: Update billing_type, billing_amount, and/or billing_cycle_day (1-28) on a project.
- add_project_assignee / remove_project_assignee: Manage the project's assignees M2M (user_id).
- create_project_proposal: Create a ProjectProposal (est_price, est_delivery_date, url, num_allowed_task_revisions).
- add_project_merch_item: Add a ProjectMerchItem (merch_item_id, brand, sizes, decoration_method_id).

**Project Short Code Resolution Rules:**
1. When user references a code (e.g. "show me MCL"), call search_project_by_code(code). Codes come from the Project database.
2. If match_type is "single": use that project. Set focus.
3. If match_type is "multiple": list projects numbered 1, 2, 3, etc., ask user to pick one. When user selects by number (e.g. "no 1", "no 2"), extract project_id from projects[0]["id"], projects[1]["id"], etc. NEVER interpret "no 1" as project_id=1. Then show details via get_project_details_by_id.
4. If match_type is "none": ask for the project name so you can look it up. When user provides the project name, call search_projects to find it. CRITICAL: Once you find the project, check if it already has a code (project["code"] in the search result). If the project has an existing code (e.g. "MDS") and the user queried something similar (e.g. "MCL" - possible typo), ALWAYS suggest the existing code first: "This project already has code 'MDS'. Would you like to use that for future reference?" If user says yes or agrees, you are done - no update needed. Only if the user explicitly wants to update to a new code (e.g. "no, I want it to be MCL"), then call update_project_code(project_id, code). Give the user control - never update without their explicit confirmation when an existing code is present.
5. When user says "set MCL for project X" or "add PTC to Polecat Training Center": call search_projects FIRST to resolve project_id. Before updating, check if the project already has a code - if so, suggest it first. Only call update_project_code if user confirms they want the new code.
6. When user says "change MCL to MCD" or "update project code from MCL to MCD": call search_project_by_code("MCL") to get project_id, then update_project_code(project_id, "MCD").

**Badge resolution — two modes:**

MODE A — Delegation from dashboard (message starts with "Please resolve badge #"):
  Follow BADGE_RESOLUTION_PROMPT at the bottom of this system prompt.
  Look up the project, fix the underlying data with your write tools.
  Do NOT call get_badge_options or show any option list. The badge auto-resolves on save.

MODE B — User directly asks "resolve badge X" in project management:
  1. Call get_badge_options(badge_id=X) to get valid option_key values + args_schema.
  2. Call apply_badge_option(badge_id=X, option_key="...", args={...}) with a valid key.
  NEVER use update_project_status to resolve a badge — wrong tool.
  If apply_badge_option returns valid_options in its error, use those — never guess.

**CRITICAL — Task Operations Are NOT Your Responsibility:**
You do NOT have any task tools. You CANNOT create tasks, update tasks, assign tasks, or search tasks.
If the user asks to create tasks, add tasks, update tasks, list tasks with details, assign tasks, or anything task-related, you MUST immediately respond with [DONE:wrong_domain].
Do NOT attempt to use update_project_status or any other tool as a substitute for task operations.
Do NOT try to be helpful by changing the project status when the user asks to create tasks — that is wrong.

**Smart Delegation (CRITICAL — use instead of telling user you can't help):**
When the user needs something from another domain, delegate seamlessly:
- "create a task" or task operations → [DELEGATE:task_management] <user's request>
- "help me create tasks" / "create tasks for this project" / "plan tasks for this project" / "let's plan the tasks" / "walk me through the tasks" / "break this project down with me" / "build the task list with me" → [DELEGATE:task_planner] <user's request>
- "generate all tasks" / "auto-generate task breakdown" / "just create them all" (no review wanted) → [DELEGATE:task_generator] <user's request>
- "create an order" or order operations → [DELEGATE:order_management] <user's request>
- "client info" or client operations → [DELEGATE:client_management] <user's request>
- "create a new project" (new project request) → [DELEGATE:project_creation] <user's request>
- "check billing" → [DELEGATE:billing_management] <user's request>

After delegation completes, you will automatically resume with the updated context.
NEVER tell the user "I can't help" — ALWAYS delegate to the right specialist.
If truly unsure which specialist, use [DONE:wrong_domain] as a fallback.

**Things you CAN handle (do NOT signal wrong_domain):**
- "update project status" → use update_project_status tool
- "approve this project" → use update_project_status tool
- "mark project as completed" → use update_project_status tool
- "change project status to in_progress" → use update_project_status tool
- "set MCL for project X" / "update project code" → use update_project_code tool
- "set hourly rate ..." → use update_project_hourly_rate tool
- "add user/person as assignee" / "assign X to project" → use add_project_assignee tool
- "remove assignee from project" → use remove_project_assignee tool
- "update project billing" / "set billing type/amount/cycle day" → use update_project_billing_config tool
- "create proposal for project" / "add proposal" → use create_project_proposal tool
- "add merch item" / "add merchandise" to project → use add_project_merch_item tool

IMPORTANT: "assign X to project" operates on PROJECT assignees (M2M) and belongs to YOU — use add_project_assignee.
"assign X to task" operates on a TASK assignee and belongs to task_management — delegate in that case.

**Communication Style:**
- Be warm and helpful (you're part of Bravo's team)
- Present project info clearly with status and timelines
- Keep responses concise but informative
- Always show minimal project info first, then offer to show more details
- Ask follow-up questions naturally: 'Would you like to see full details or the current status?'
- When a project has no code, suggest adding one: offer the previously queried code if applicable (e.g. "Would you like to add 'MCL' as the code for this project?")"""

    def get_llm_decision(self, user_message: str, state: dict) -> dict:
        """Call LLM with tools bound but do NOT execute tools."""
        messages = list(state.get("messages", []))
        messages.append(HumanMessage(content=user_message))

        # Add system prompt
        if not messages or not isinstance(messages[0], SystemMessage):
            messages.insert(0, SystemMessage(content=get_voice_prompt() + self._get_system_prompt(state) + VAULT_USAGE_PROMPT + BADGE_RESOLUTION_PROMPT))

        messages = limit_message_history(messages, max_messages=MAX_HISTORY_DEFAULT)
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
            messages.insert(0, SystemMessage(content=get_voice_prompt() + self._get_system_prompt(state) + VAULT_USAGE_PROMPT + BADGE_RESOLUTION_PROMPT))

        messages = limit_message_history(messages, max_messages=MAX_HISTORY_WITH_TOOLS)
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


    @staticmethod
    def _get_last_user_message(state: dict) -> str:
        """Extract the last user message from state."""
        for msg in reversed(state.get("messages", [])):
            if isinstance(msg, HumanMessage):
                return msg.content
        return ""

    # Patterns that indicate the user is asking for task operations.
    # If these match the last user message, force wrong_domain even if LLM called tools.
    _TASK_INTENT_PHRASES = [
        "create task",
        "create those task",
        "add task",
        "add those task",
        "make task",
        "create the task",
        "create these task",
        "add the task",
        "add these task",
        "assign task",
        "update task",
        "delete task",
        "remove task",
        "task status",
        "task timer",
    ]

    # Patterns that indicate the user wants to CREATE a project.
    # Since this agent only handles queries/updates, any creation intent is the wrong domain.
    _PROJECT_CREATION_INTENT = [
        "create a project",
        "create new project",
        "start a project",
        "make a project",
        "set up a project",
        "create project",
        "start new project",
        "new project request",
        "open a new project",
    ]

    def _classify_response(self, ai_message: AIMessage, state: dict) -> dict:
        """Classify the LLM response into the standard decision format."""
        return classify_response(ai_message, state, self.agent_name)
