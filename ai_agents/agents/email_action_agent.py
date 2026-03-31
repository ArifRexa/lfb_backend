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

from django.conf import settings
from langchain_openai import ChatOpenAI
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langchain.tools import BaseTool

from ai_agents.utils.messages import sanitize_messages, limit_message_history
from ai_agents.context.focus import format_focus_for_prompt
from ai_agents.tools.email_action_tools import (
    CreateTaskFromEmailTool,
    CreateProjectFromEmailTool,
    SuggestEmailResponseTool,
)
from ai_agents.tools.email_tools import (
    SearchEmailsTool,
    GetEmailDetailTool,
    GetRecentEmailsTool,
    LinkSenderToClientTool,
    LinkSenderToProjectTool,
    PrepareProjectFromEmailTool,
)
from ai_agents.tools.email_analysis_tools import (
    ClassifyEmailIntentTool,
    ExtractActionItemsTool,
)
from ai_agents.tools.memory_tools import RememberPreferenceTool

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
        self.llm = ChatOpenAI(
            model=model_name,
            temperature=temperature,
            max_tokens=2000,
            api_key=settings.OPENAI_API_KEY,
        )
        self.tools = self._get_tools()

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
        ]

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

**When to signal wrong domain:**
- "show me purchase orders" → use [DONE:wrong_domain]
- "update task status" → use [DONE:wrong_domain] (that's TaskManagementAgent)
- "check inventory" → use [DONE:wrong_domain]
NEVER say "I can't help" without including [DONE:wrong_domain].

**Communication Style:**
- Always reference the email subject and sender for context
- Show what was created with IDs
- If creating a task, suggest linking it to a project if not already done"""

    def get_llm_decision(self, user_message: str, state: dict) -> dict:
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

    def continue_with_tool_results(self, tool_results: list[ToolMessage], state: dict) -> dict:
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

    _WRONG_DOMAIN_PHRASES = [
        "unable to assist", "can't help with", "cannot help with",
        "not my area", "outside my scope", "beyond my capabilities",
        "i'm not able to", "i am not able to", "not within my domain",
    ]

    def _classify_response(self, ai_message: AIMessage, state: dict) -> dict:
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

        if not done and not tool_calls and content:
            content_lower = content.lower()
            if any(phrase in content_lower for phrase in self._WRONG_DOMAIN_PHRASES):
                done = True
                done_reason = "wrong_domain"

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
