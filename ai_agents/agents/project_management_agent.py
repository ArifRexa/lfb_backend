"""Project Management Agent

Handles project queries and project status updates. Routes all task operations (search, analytics, CRUD) to TaskManagementAgent and includes [DONE:wrong_domain] when the user asks outside this domain.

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
    # Project query tools
    SearchProjectsTool,
    SearchProjectByCodeTool,
    GetProjectStatsTool,
    GetClientProjectsTool,
    GetProjectDetailsTool,
    GetProjectDetailsByIdTool,
    # Project code update
    UpdateProjectCodeTool,
    # Project write tools
    UpdateProjectStatusTool,
    RememberPreferenceTool,
)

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
            SearchProjectByCodeTool(),
            GetProjectStatsTool(),
            GetClientProjectsTool(),
            GetProjectDetailsTool(),
            GetProjectDetailsByIdTool(),
            UpdateProjectCodeTool(),
            # Project write (requires HITL approval)
            UpdateProjectStatusTool(),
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
        if not focus.get("project") and agent_context.get("project_id"):
            focus.setdefault(
                "project",
                {
                    "id": agent_context["project_id"],
                    "code": agent_context.get("project_code", ""),
                    "name": "",
                },
            )

        user_context = state.get("user_context", [])
        context_section = format_focus_for_prompt(focus, user_context=user_context)
        if context_section:
            context_section = "\n" + context_section + "\n"

        return f"""You are Bravo's project management specialist.
Today is {today}.
{context_section}
You handle project queries, lookups, and statistics only.

If focus context is shown above, use those IDs directly instead of searching again.
When the user says "their projects" or "that client", refer to the focused entity.
Use smart_search with context_client_id/context_project_id from focus to narrow results.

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
- search_projects: Find projects by name, code, or client (returns minimal details)
- get_project_stats: Get overall project statistics
- get_client_projects: Get all projects for a specific client (returns minimal details)
- get_project_details: Get full details of a project by ID (includes assets, merch items, sub-requests)
- get_project_details_by_id: Get standardized full details with task summary (unified format)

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

**Project Short Code Resolution Rules:**
1. When user references a code (e.g. "show me MCL"), call search_project_by_code(code). Codes come from the Project database.
2. If match_type is "single": use that project. Set focus.
3. If match_type is "multiple": list projects numbered 1, 2, 3, etc., ask user to pick one. When user selects by number (e.g. "no 1", "no 2"), extract project_id from projects[0]["id"], projects[1]["id"], etc. NEVER interpret "no 1" as project_id=1. Then show details via get_project_details_by_id.
4. If match_type is "none": ask for the project name so you can look it up. When user provides the project name, call search_projects to find it. CRITICAL: Once you find the project, check if it already has a code (project["code"] in the search result). If the project has an existing code (e.g. "MDS") and the user queried something similar (e.g. "MCL" - possible typo), ALWAYS suggest the existing code first: "This project already has code 'MDS'. Would you like to use that for future reference?" If user says yes or agrees, you are done - no update needed. Only if the user explicitly wants to update to a new code (e.g. "no, I want it to be MCL"), then call update_project_code(project_id, code). Give the user control - never update without their explicit confirmation when an existing code is present.
5. When user says "set MCL for project X" or "add PTC to Polecat Training Center": call search_projects FIRST to resolve project_id. Before updating, check if the project already has a code - if so, suggest it first. Only call update_project_code if user confirms they want the new code.
6. When user says "change MCL to MCD" or "update project code from MCL to MCD": call search_project_by_code("MCL") to get project_id, then update_project_code(project_id, "MCD").

**CRITICAL — Task Operations Are NOT Your Responsibility:**
You do NOT have any task tools. You CANNOT create tasks, update tasks, assign tasks, or search tasks.
If the user asks to create tasks, add tasks, update tasks, list tasks with details, assign tasks, or anything task-related, you MUST immediately respond with [DONE:wrong_domain].
Do NOT attempt to use update_project_status or any other tool as a substitute for task operations.
Do NOT try to be helpful by changing the project status when the user asks to create tasks — that is wrong.

**When to signal wrong domain (CRITICAL):**
If the user asks about something you CANNOT handle with your tools, you MUST include [DONE:wrong_domain] in your response.
Examples that need [DONE:wrong_domain]:
- "create tasks" / "create those tasks" / "add tasks" → [DONE:wrong_domain]
- "please create those task on this project" → [DONE:wrong_domain]
- "search tasks" → [DONE:wrong_domain]
- "show pending tasks" → [DONE:wrong_domain]
- "create a new task" → [DONE:wrong_domain]
- "update task status" → [DONE:wrong_domain]
- "task workload" → [DONE:wrong_domain]
- "update client phone" → [DONE:wrong_domain]
- "find client John" → [DONE:wrong_domain]
- "create an order" → [DONE:wrong_domain]
- "create a new project" → you handle queries only, not creation → [DONE:wrong_domain]
- "find emails for this project" → [DONE:wrong_domain]
- "show me emails" → [DONE:wrong_domain]
- "latest emails" → [DONE:wrong_domain]
- "email thread" → [DONE:wrong_domain]
- "attachments from email" → [DONE:wrong_domain]
NEVER say "I can't help" or "I'm unable to" without also including [DONE:wrong_domain].
Rule: if you cannot do it yourself, ALWAYS signal [DONE:wrong_domain] so another agent can handle it.

**Things you CAN handle (do NOT signal wrong_domain):**
- "update project status" → use update_project_status tool
- "approve this project" → use update_project_status tool
- "mark project as completed" → use update_project_status tool
- "change project status to in_progress" → use update_project_status tool
- "set MCL for project X" / "update project code" → use update_project_code tool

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
        "unable to search",
        "unable to access",
        "unable to retrieve",
        "unable to find email",
        "can't help with",
        "cannot help with",
        "can't search",
        "cannot search",
        "not my area",
        "outside my scope",
        "beyond my capabilities",
        "i'm not able to",
        "i am not able to",
        "i'm unable to",
        "i am unable to",
        "reach out to someone",
        "not within my domain",
        "check your email client",
        "check your email",
        "don't have access to email",
        "no access to email",
        "can't create new projects",
        "cannot create new projects",
        "i can't create projects",
        "i cannot create projects",
        "i'm not able to create",
        "i am not able to create",
    ]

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
        content = ai_message.content if hasattr(ai_message, "content") else ""
        tool_calls = ai_message.tool_calls if hasattr(ai_message, "tool_calls") else []

        # Programmatic guard: if user asked for task operations, force wrong_domain
        # regardless of what the LLM decided to do (prevents misuse of project tools)
        last_user_msg = self._get_last_user_message(state)
        if last_user_msg:
            msg_lower = last_user_msg.lower()
            if any(phrase in msg_lower for phrase in self._TASK_INTENT_PHRASES):
                logger.info(
                    "[%s] Task intent detected in '%s' — forcing wrong_domain",
                    self.agent_name,
                    last_user_msg[:60],
                )
                return {
                    "response_type": "done",
                    "ai_message": AIMessage(
                        content="Let me route you to the task management specialist "
                        "who can handle task creation and updates."
                    ),
                    "tool_calls": [],
                    "route_to": None,
                    "state": state,
                    "done": True,
                    "done_reason": "wrong_domain",
                    "done_data": {},
                }

            # Programmatic guard: if user asked for project creation, force wrong_domain
            # regardless of what the LLM decided to do (prevents misuse of project tools)
            if any(phrase in msg_lower for phrase in self._PROJECT_CREATION_INTENT):
                logger.info(
                    "[%s] Project CREATION intent detected in '%s' — forcing wrong_domain",
                    self.agent_name,
                    last_user_msg[:60],
                )
                return {
                    "response_type": "done",
                    "ai_message": AIMessage(
                        content="I can help you manage existing projects, but let me route you to our "
                        "Project Creation specialist to get this new project set up."
                    ),
                    "tool_calls": [],
                    "route_to": None,
                    "state": state,
                    "done": True,
                    "done_reason": "wrong_domain",
                    "done_data": {},
                }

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
