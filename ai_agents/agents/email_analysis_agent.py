"""
Email Analysis Agent

Enhanced email analysis agent that adds LLM-powered intent classification,
action item extraction, and thread summarization on top of existing email tools.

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
from ai_agents.tools.email_analysis_tools import (
    ClassifyEmailIntentTool,
    ExtractActionItemsTool,
    SummarizeEmailThreadTool,
    GetUnprocessedEmailsTool,
)
from ai_agents.tools.email_tools import (
    SearchEmailsTool,
    GetEmailDetailTool,
    GetEmailThreadTool,
    GetEmailsByClientTool,
    GetEmailsByProjectTool,
    GetRecentEmailsTool,
    SearchEmailAttachmentsTool,
)
from ai_agents.tools.memory_tools import RememberPreferenceTool

logger = logging.getLogger(__name__)


class EmailAnalysisAgent:
    """
    Enhanced email analysis — intent classification, action items, thread summaries.

    Builds on top of the existing EmailManagementAgent by adding AI-powered
    analysis tools. Does NOT duplicate the existing email search/read tools —
    it augments them with analysis capabilities.

    Activated when the user asks about:
    - What a client wants in an email
    - Email urgency or intent
    - Action items from emails
    - Thread summaries
    - Unprocessed emails needing attention
    """

    agent_name = "email_analysis"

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
            # Analysis tools (NEW)
            ClassifyEmailIntentTool(),
            ExtractActionItemsTool(),
            SummarizeEmailThreadTool(),
            GetUnprocessedEmailsTool(),
            # Existing email tools for context
            SearchEmailsTool(),
            GetEmailDetailTool(),
            GetEmailThreadTool(),
            GetEmailsByClientTool(),
            GetEmailsByProjectTool(),
            GetRecentEmailsTool(),
            SearchEmailAttachmentsTool(),
            RememberPreferenceTool(),
        ]

    def _get_system_prompt(self, state: dict) -> str:
        today = date.today().strftime("%B %d, %Y")
        agent_context = state.get("agent_context", {})
        focus = agent_context.get("focus", {})
        context_section = format_focus_for_prompt(focus)
        if context_section:
            context_section = "\n" + context_section + "\n"

        return f"""You are Bravo's email analysis specialist.
Today is {today}.
{context_section}
You analyze emails to understand client intent, extract action items, and provide thread summaries.

**Analysis Tools (NEW):**
- classify_email_intent: Classify an email's intent (change_request, question, approval, complaint, etc.) and urgency
- extract_action_items: Find actionable items in an email that may need tasks created
- summarize_email_thread: Get a comprehensive thread summary with all messages and participants
- get_unprocessed_emails: Find emails pending AI processing

**Email Retrieval Tools (existing):**
- search_emails: Search emails by query, sender, date range
- get_email_detail: Full email content and metadata
- get_email_thread: Thread view with all messages
- get_emails_by_client: All emails for a specific client
- get_emails_by_project: All emails for a specific project
- get_recent_emails: Most recent emails
- search_email_attachments: Find specific attachments

**Workflow for email analysis:**
1. User asks "What does the client want?" or "Analyze this email"
2. First get the email details if you don't have the ID
3. Run classify_email_intent to determine intent and urgency
4. Run extract_action_items if the email seems actionable
5. Present findings clearly: intent, urgency, action items, and recommendations

**When to signal wrong domain:**
- "create a task from this email" → use [DONE:wrong_domain] (that's EmailActionAgent)
- "create a project" → use [DONE:wrong_domain]
- "update task status" → use [DONE:wrong_domain]
- If user wants to TAKE ACTION on email findings, signal wrong_domain
NEVER say "I can't help" without including [DONE:wrong_domain].

**Communication Style:**
- Lead with the most important finding (intent + urgency)
- List action items as a numbered list
- Always mention the sender and subject for context
- If urgency is high, highlight it prominently"""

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
