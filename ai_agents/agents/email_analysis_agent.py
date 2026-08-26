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
    SearchEmailAttachmentsTool,
    SearchProjectEmailsTool,
)
from ai_agents.tools.memory_tools import GetRecentEmailsTool, RememberPreferenceTool

from ai_agents.agents.delegation_mixin import classify_response
from ai_agents.tools.agent_handoff import get_handoff_tools_for_agent
from ai_agents.agents.base import get_llm
from ai_agents.observability.invoke import invoke_with_trace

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
            SearchProjectEmailsTool(),
            GetRecentEmailsTool(),
            SearchEmailAttachmentsTool(),
            RememberPreferenceTool(),
        ] + get_handoff_tools_for_agent(self.agent_name)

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
2. ALWAYS call get_email_detail(email_id) first to get the full body text — search results only have a 200-char snippet which is NOT enough for analysis
3. Run classify_email_intent to determine intent and urgency
4. Run extract_action_items if the email seems actionable
5. Present findings clearly: intent, urgency, action items, and recommendations

**CRITICAL: Never answer questions about email content using only search snippets. Always fetch the full email body with get_email_detail first.**

**Smart Delegation (CRITICAL — use instead of telling user you can't help):**
When the user needs something from another domain, delegate seamlessly using [DELEGATE:agent_name] followed by the request.
Available specialists: client_management, project_management, project_creation, task_management, order_management, billing_management, purchase_order_management, shipment_management, email_management, email_action, email_analysis, opportunity_management, proposal_management, inventory_management, slack_management.

After delegation completes, you will automatically resume with the updated context.
NEVER tell the user "I can't help" — ALWAYS delegate to the right specialist.
If truly unsure which specialist, use [DONE:wrong_domain] as a fallback.

**Communication Style:**
- Lead with the most important finding (intent + urgency)
- List action items as a numbered list
- Always mention the sender and subject for context
- If urgency is high, highlight it prominently"""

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

    def continue_with_tool_results(
        self, tool_results: list[ToolMessage], state: dict
    ) -> dict:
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
