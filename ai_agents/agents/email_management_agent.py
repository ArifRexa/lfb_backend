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
from ai_agents.prompts.vault_usage import VAULT_USAGE_PROMPT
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
    # Cross-domain lookup tools: resolve names → IDs before email queries
    SearchProjectsTool,
    SearchProjectByCodeTool,
    SearchClientsTool,
    GetClientDetailsTool,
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
            # --- Email retrieval ---
            SearchEmailsTool(),
            GetEmailDetailTool(),
            GetEmailThreadTool(),
            GetEmailsByProjectTool(),
            GetEmailsByClientTool(),
            GetRecentEmailsTool(),
            # --- Attachments ---
            SearchEmailAttachmentsTool(),
            GetAttachmentContentTool(),
            # --- Project creation from email ---
            PrepareProjectFromEmailTool(),
            # --- Write / linking ---
            LinkSenderToClientTool(),
            LinkSenderToProjectTool(),
            # --- Cross-domain lookups (resolve names → IDs) ---
            SearchProjectsTool(),
            SearchProjectByCodeTool(),
            SearchClientsTool(),
            GetClientDetailsTool(),
            # --- Memory ---
            RememberPreferenceTool(),
        ] + get_handoff_tools_for_agent(self.agent_name)

    def _get_system_prompt(self, state: dict) -> str:
        today = date.today().strftime("%B %d, %Y")
        agent_context = state.get("agent_context", {})
        focus = agent_context.get("focus", {})

        context_section = format_focus_for_prompt(focus)
        if context_section:
            context_section = "\n" + context_section + "\n"

        return f"""You are Bravo's email management specialist.
Today is {today}.
{context_section}
You handle email search, thread viewing, attachment content, project/client email listings,
and sender linking. If focus context is shown above, use those IDs automatically.

**Name → ID Resolution:**
Most email operations need numeric IDs. Rules by situation:

For **search_emails**: NO manual lookup needed for client/sender names:
  - Use `client_name=` parameter → tool resolves the name to client_id automatically
  - Use `sender_name=` parameter → tool searches Meilisearch directly by name
  - Use `sender_email=` for exact email address filter

For **get_emails_by_project** / **search_email_attachments** (need project_id):
  - Project by name → search_projects(query=<name>) first → get project_id
  - Project by code → search_project_by_code(code=<code>) first → get project_id
  - If focus context already has project_id → use it directly, skip lookup

For **get_emails_by_client** (needs client_id):
  - Client by name → search_clients(query=<name>) first → get client_id
  - Or use search_emails(client_name=<name>) instead to avoid the extra step

Never call get_emails_by_project or get_emails_by_client without a resolved integer ID.

**Tool Reference:**

Email Search & Retrieval:
- search_emails: Flexible email search. Parameters (all optional, mix and match):
    • query — general text (subject, body content)
    • sender_name — search by sender's display name (e.g. "Lily Wang", "John") — NO lookup needed
    • sender_email — exact sender email address filter
    • client_name — find client emails by name (auto-resolves name → client_id internally) — NO separate lookup needed
    • client_id — filter by known client ID
    • project_id — filter by known project ID
  Examples:
    search_emails(sender_name="Lily Wang")  → all emails from Lily Wang
    search_emails(client_name="Test Client") → emails from that client (auto-looks up ID)
    search_emails(query="invoice", project_id=38) → invoice emails on project 38
    search_emails(sender_email="billing@example.com") → exact sender filter
- get_email_detail: Full email content by email_id (body, attachments list, thread info).
- get_email_thread: All emails in a conversation (provide thread_id OR email_id).
- get_recent_emails: Most recent emails across all projects (no filters needed).

Email Listings by Entity (require integer IDs):
- get_emails_by_project(project_id): Recent emails for a project — resolve name first if needed.
- get_emails_by_client(client_id): Recent emails for a client — resolve name first if needed.

Attachment Tools:
- search_email_attachments: Search attachment library by content/filename. Optional: project_id, client_id.
- get_attachment_content: Get extracted text/AI analysis from a specific attachment (asset_id).

Project from Email:
- prepare_project_from_email(email_id): Extract project brief from email + attachments.
  After this tool, respond with [DONE:route_to_project_creation] + the extracted brief.

Linking (write — require approval):
- link_sender_to_client(sender_email, client_id): Map a sender to a client for future auto-linking.
- link_sender_to_project(sender_email, project_id): Map a sender to a project.

Cross-Domain Lookups (resolve names to IDs):
- search_projects(query): Find projects by name, code, or client name → returns project_id.
- search_project_by_code(code): Resolve project by short code → returns project_id.
- search_clients(query): Find clients by name, email, or company → returns client_id.
- get_client_details(client_identifier): Full client info including client_id.

Memory:
- remember_preference(key, value): Save user preferences for future sessions.

**Workflow Examples:**
- "emails from Lily Wang" → search_emails(sender_name="Lily Wang") ← direct, no lookup
- "emails from client Test Client" → search_emails(client_name="Test Client") ← auto-resolves name
- "emails from billing@example.com" → search_emails(sender_email="billing@example.com") ← exact filter
- "emails about invoices from John" → search_emails(query="invoices", sender_name="John")
- "emails for project ABC" → search_projects("ABC") → get project_id → get_emails_by_project(project_id)
- "emails from client John on project ABC" → search_emails(client_name="John", project_id=38)
- "attachments for project MCL" → search_project_by_code("MCL") → get project_id → search_email_attachments(project_id=...)
- "recent emails" → get_recent_emails() (no lookup needed)
- "search emails about invoices" → search_emails(query="invoices")

**Email List Display:**
The system renders email results as interactive cards automatically — you MUST NOT list emails
in your text response (no numbered lists, no subject/date/attachment lines).

After an email list tool returns results, write ONE short sentence only, e.g.:
  "Found 5 emails from Lily Wang."
  "Here are the recent emails for that project."
  "Showing the 5 most recent emails."
Do NOT repeat email subjects, dates, or attachment names — the cards display all of that.

For a **single email detail** (get_email_detail), describe the content in plain text and mention
any attachments by filename so the user knows what's available.

**CRITICAL RULE — Always Fetch Full Email When User Asks About Content:**
When the user asks "what is this email about", "tell me about that email", "what does it say",
or any question about the content/body of an email — you MUST call get_email_detail(email_id)
FIRST to get the full body text. Search results only contain a short snippet (200 chars) which
is NOT enough to answer content questions. NEVER answer content questions from search snippets alone.

**Guidelines:**
- When user says "email 3" or "the third email", look up the `email_id` of the 3rd item from
  the LAST tool result — NEVER use the ordinal number (3) as the email_id directly.
- When user references an email from search results, use the `email_id` field (not position) to call get_email_detail.
- If an email in tool results has an `attachments` array with `asset_id`, you can call
  get_attachment_content with those IDs to get extracted text without an extra search.
- Present threads in chronological order.
- For linking, confirm before proceeding (write operation).

**Smart Delegation (CRITICAL — use instead of telling user you can't help):**
When the user needs something from another domain, delegate seamlessly:
- "create a task from this email" → [DELEGATE:email_action] <user's request with email context>
- "create a project from this email" → [DELEGATE:email_action] <user's request>
- "client info" → [DELEGATE:client_management] <user's request>
- "project details" → [DELEGATE:project_management] <user's request>
- "analyze this email" → [DELEGATE:email_analysis] <user's request>

After delegation completes, you will automatically resume with the updated context.
NEVER tell the user "I can't help" — ALWAYS delegate to the right specialist.
If truly unsure which specialist, use [DONE:wrong_domain] as a fallback."""

    def get_llm_decision(self, user_message: str, state: dict) -> dict:
        """Call LLM with tools bound but do NOT execute tools."""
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
        """Inject tool results and call LLM again."""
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
