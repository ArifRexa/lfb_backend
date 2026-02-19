"""
Email Management Agent

Domain agent for email search, thread viewing, attachment lookup, and sender linking.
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
    SearchEmailsTool,
    GetEmailDetailTool,
    GetEmailThreadTool,
    SearchEmailAttachmentsTool,
    GetEmailsByProjectTool,
    GetEmailsByClientTool,
    GetAttachmentContentTool,
    PrepareProjectFromEmailTool,
    LinkSenderToClientTool,
    LinkSenderToProjectTool,
    RememberPreferenceTool,
    GetRecentEmailsTool,
)

logger = logging.getLogger(__name__)


class EmailManagementAgent:
    """
    Handles email search, thread navigation, attachment lookup, and sender linking.

    Activated when the user needs to:
    - Search for emails by content, sender, or client
    - View email thread conversations
    - Find email attachments
    - Summarize email conversations
    - Link senders to clients/projects
    """

    agent_name = "email_management"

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
            SearchEmailsTool(),
            GetEmailDetailTool(),
            GetEmailThreadTool(),
            SearchEmailAttachmentsTool(),
            GetEmailsByProjectTool(),
            GetEmailsByClientTool(),
            GetAttachmentContentTool(),
            PrepareProjectFromEmailTool(),
            LinkSenderToClientTool(),
            LinkSenderToProjectTool(),
            GetRecentEmailsTool(),
            RememberPreferenceTool(),
        ]

    def _get_system_prompt(self, state: dict) -> str:
        today = date.today().strftime("%B %d, %Y")
        agent_context = state.get("agent_context", {})
        focus = agent_context.get("focus", {})

        context_section = format_focus_for_prompt(focus)
        if context_section:
            context_section = "\n" + context_section + "\n"

        return f"""You are Scout's email management specialist.
Today is {today}.
{context_section}
You are Adam's primary interface for email-based business operations. You handle email search,
thread viewing, attachment content, project/client email listings, and sender linking.

If focus context is shown above, use those IDs to filter searches automatically.

**Available Tools:**

Email Search & Retrieval:
- search_emails: Search emails by subject, body, sender, attachment filenames. Supports filtering by client_id, project_id, sender_email.
- get_email_detail: Get full email content by ID (body, attachments, thread info).
- get_email_thread: Get all emails in a conversation thread (by thread_id or email_id).
- search_email_attachments: Search for email attachments in the asset library.

Email Listings:
- get_emails_by_project: List recent emails for a specific project (newest first).
- get_emails_by_client: List recent emails for a specific client (newest first).

Attachment Content:
- get_attachment_content: Get extracted text/analysis from an email attachment (PDF, image, etc.).

Project Preparation:
- prepare_project_from_email: Extract project-relevant info from an email + its attachments.
  After using this tool, include [DONE:route_to_project_creation] with the extracted brief
  so the supervisor routes to the project creation agent.

Recent Emails:
- get_recent_emails: Get the most recent emails across all projects (newest first).

Sender Linking (write operations):
- link_sender_to_client: Link a sender email to a client for auto-linking future emails.
- link_sender_to_project: Link a sender email to a project.

Memory:
- remember_preference: Save a user preference for future sessions (e.g. preferred formats, defaults).

**Guidelines:**
- When searching, use hybrid search for best results
- When showing email results, include subject, sender, date, and a snippet
- When showing threads, present emails in chronological order
- When summarizing emails, extract key points and action items
- For linking operations, confirm with the user before proceeding
- Present attachment search results with file names and types
- When asked about attachment content, use get_attachment_content to get extracted text
- When asked to create a project from email, use prepare_project_from_email first

**When to signal wrong domain (CRITICAL):**
If the user asks about something you CANNOT handle with your tools, include [DONE:wrong_domain] in your response.
Examples: "create a task", "update project status", "find a client" → [DONE:wrong_domain]
NEVER say "I can't help" WITHOUT also including [DONE:wrong_domain].

**Communication Style:**
- Be warm and helpful (you're part of Scout's team)
- Present email info clearly with dates and senders
- Summarize long email bodies concisely
- Highlight important action items from emails"""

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

    _WRONG_DOMAIN_PHRASES = [
        "unable to assist",
        "can't help with",
        "cannot help with",
        "not my area",
        "outside my scope",
        "beyond my capabilities",
        "i'm not able to",
        "i am not able to",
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

        # Fallback: detect implicit wrong_domain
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
