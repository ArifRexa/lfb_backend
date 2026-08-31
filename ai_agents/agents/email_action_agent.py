"""
Email Action Agent

Takes action based on email content — creating tasks, projects, or drafting responses.
Delegates to existing agents for complex operations.

Unified agent contract:
- get_llm_decision(user_message, state) -> decision dict
- continue_with_tool_results(tool_results, state) -> decision dict
- get_tool_by_name(name) -> BaseTool | None
"""

import logging
from datetime import date
from ai_agents.prompts.vault_usage import VAULT_USAGE_PROMPT
from ai_agents.prompts.voice import get_voice_prompt
from ai_agents.tools.shared_registry import get_shared_tools_for_agent

from django.conf import settings
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langchain.tools import BaseTool

from ai_agents.utils.messages import (
    sanitize_messages,
    limit_message_history,
    MAX_HISTORY_DEFAULT,
    MAX_HISTORY_WITH_TOOLS,
)
from ai_agents.context.focus import format_focus_for_prompt
from ai_agents.tools.email_action_tools import (
    CreateTaskFromEmailTool,
    CreateProjectFromEmailTool,
    SuggestEmailResponseTool,
)
from ai_agents.tools.email_tools import (
    SearchEmailsTool,
    GetEmailDetailTool,
    LinkSenderToClientTool,
    LinkSenderToProjectTool,
    PrepareProjectFromEmailTool,
)
from ai_agents.tools.memory_tools import GetRecentEmailsTool
from ai_agents.tools.email_analysis_tools import (
    ClassifyEmailIntentTool,
    ExtractActionItemsTool,
)
from ai_agents.tools.memory_tools import RememberPreferenceTool

from ai_agents.agents.delegation_mixin import classify_response
from ai_agents.tools.agent_handoff import get_handoff_tools_for_agent
from ai_agents.agents.base import get_llm
from ai_agents.observability.invoke import invoke_with_trace

logger = logging.getLogger(__name__)


class EmailActionAgent:
    """
    Takes action on emails — creates tasks, projects, or drafts responses.

    Activated when the user wants to:
    - Create a task from an email's action items
    - Create a project based on an email request
    - Draft a response to an email
    - Link senders to clients/projects
    """

    agent_name = "email_action"

    def __init__(self, model_name: str = "gpt-4o-mini", temperature: float = 0.3):
        self.llm = get_llm(
            fast=True,
            temperature=temperature,
            max_tokens=2000,
        )
        self.tools = self._get_tools()
        # Merge universal (vault) + agent-scoped shared read tools so the LLM can see them.
        self.tools = self.tools + [
            t for t in get_shared_tools_for_agent(self.agent_name)
            if t.name not in {tool.name for tool in self.tools}
        ]
    def _get_tools(self) -> list[BaseTool]:
        return [
            # Action tools (NEW)
            CreateTaskFromEmailTool(),
            CreateProjectFromEmailTool(),
            SuggestEmailResponseTool(),
            # Analysis tools for context
            ClassifyEmailIntentTool(),
            ExtractActionItemsTool(),
            # Existing email tools
            SearchEmailsTool(),
            GetEmailDetailTool(),
            GetRecentEmailsTool(),
            LinkSenderToClientTool(),
            LinkSenderToProjectTool(),
            PrepareProjectFromEmailTool(),
            RememberPreferenceTool(),
        ] + get_handoff_tools_for_agent(self.agent_name)

    def _get_system_prompt(self, state: dict) -> str:
        today = date.today().strftime("%B %d, %Y")
        agent_context = state.get("agent_context", {})
        focus = agent_context.get("focus", {})
        context_section = format_focus_for_prompt(focus)
        if context_section:
            context_section = "\n" + context_section + "\n"

        return f"""You are Bravo's email action specialist.
Today is {today}.
{context_section}
You take action based on email content — creating tasks, projects, or drafting responses.

**Action Tools:**
- create_task_from_email: Create a task from email content (HITL required)
  - Needs: email_id, task_name. Optional: description, project_id, assignee_id, priority, due_date
  - Auto-extracts context from email body for task description
  - Links task to email's project if available
- create_project_from_email: Create a project request from email (HITL required)
  - Needs: email_id. Optional: project_name, work_type_id
  - Auto-uses email subject as project name
  - Auto-links to email's client
- suggest_email_response: Get context for drafting a reply (read-only)
  - Provides email context for you to compose a response
  - Does NOT send the email

**Analysis Tools (for context gathering):**
- classify_email_intent: Understand what the email is about
- extract_action_items: Find actionable items

**Existing Email Tools:**
- search_emails, get_email_detail, get_recent_emails
- link_sender_to_client, link_sender_to_project (HITL required)
- prepare_project_from_email: Legacy project prep tool

**Workflow:**
1. User says "Create a task from this email" or "Set up a project based on email #42"
2. Get email details if needed
3. Optionally classify intent and extract action items for context
4. Create the task or project using the appropriate tool
5. Confirm what was created with IDs and links

**Smart Delegation (CRITICAL — use instead of telling user you can't help):**
When the user needs something from another domain, delegate seamlessly:
- "search emails" or email lookup → [DELEGATE:email_management] <user's request>
- "client info" or client lookup → [DELEGATE:client_management] <user's request>
- "project details" → [DELEGATE:project_management] <user's request>
- "analyze email" → [DELEGATE:email_analysis] <user's request>

After delegation completes, you will automatically resume with the updated context.
NEVER tell the user "I can't help" — ALWAYS delegate to the right specialist.
If truly unsure which specialist, use [DONE:wrong_domain] as a fallback.

**Communication Style:**
- Always reference the email subject and sender for context
- Show what was created with IDs
- If creating a task, suggest linking it to a project if not already done"""

    def get_llm_decision(self, user_message: str, state: dict) -> dict:
        messages = list(state.get("messages", []))
        messages.append(HumanMessage(content=user_message))

        if not messages or not isinstance(messages[0], SystemMessage):
            messages.insert(0, SystemMessage(content=get_voice_prompt() + self._get_system_prompt(state) + VAULT_USAGE_PROMPT))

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

    def continue_with_tool_results(self, tool_results: list[ToolMessage], state: dict) -> dict:
        messages = list(state.get("messages", []))
        messages.extend(tool_results)

        if not messages or not isinstance(messages[0], SystemMessage):
            messages.insert(0, SystemMessage(content=get_voice_prompt() + self._get_system_prompt(state) + VAULT_USAGE_PROMPT))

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
