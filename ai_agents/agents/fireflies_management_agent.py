"""
Fireflies Management Agent

Domain agent for Fireflies meeting queries and order intake from transcripts.
Owns 5 tools covering meeting search, details, statistics, and participant lookup.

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
    SearchFirefliesMeetingsTool,
    GetFirefliesMeetingDetailsTool,
    GetFirefliesStatisticsTool,
    FindMeetingsByParticipantTool,
    GetTodaysFirefliesMeetingsTool,
    RememberPreferenceTool,
    SearchClientsTool,
    CreateClientTool,
)

from ai_agents.agents.delegation_mixin import classify_response
from ai_agents.tools.agent_handoff import get_handoff_tools_for_agent

logger = logging.getLogger(__name__)


class FirefliesManagementAgent:
    """
    Handles Fireflies meeting queries and order intake from transcripts.

    This agent is activated when the user needs to:
    - Search Fireflies meetings by date, participant, or content
    - Get details of specific meetings
    - View meeting statistics
    - Find meetings involving specific people
    - Get today's meetings
    - Process meeting transcripts for order creation

    Returns done=True with done_reason="wrong_domain" when the user
    asks about something outside Fireflies meeting management.
    """

    agent_name = "fireflies_management"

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
            SearchFirefliesMeetingsTool(),
            GetFirefliesMeetingDetailsTool(),
            GetFirefliesStatisticsTool(),
            FindMeetingsByParticipantTool(),
            GetTodaysFirefliesMeetingsTool(),
            SearchClientsTool(),
            CreateClientTool(),
            RememberPreferenceTool(),
        ] + get_handoff_tools_for_agent(self.agent_name)

    def _get_system_prompt(self, state: dict) -> str:
        today = date.today().strftime("%B %d, %Y")
        agent_context = state.get("agent_context", {})
        focus = agent_context.get("focus", {})

        context_section = format_focus_for_prompt(focus)
        if context_section:
            context_section = "\n" + context_section + "\n"

        return f"""You are Bravo's Fireflies meeting specialist.
Today is {today}.
{context_section}
You handle all queries about Fireflies meeting recordings, transcripts, and order extraction.
You can also create client profiles from Fireflies meeting organizer/participant information.

**Available Tools:**

Fireflies Meeting Tools:
- search_fireflies_meetings: Search meetings by query text, organizer email, participant email, date range, or processing status
- get_fireflies_meeting_details: Get full details of a specific meeting (transcript, summary, action items, participants)
- get_fireflies_statistics: Get overview stats about all meetings (total count, processing status, top organizers)
- find_meetings_by_participant: Find all meetings where a specific person participated
- get_todays_fireflies_meetings: Quick access to all of today's meetings

Client Management Tools:
- search_clients: Find existing clients by name, email, or company
- create_client: Create a new client profile with name, email, phone, company, address, website

**Common Query Patterns:**

- "today's meetings" or "meetings today" -> use get_todays_fireflies_meetings
- "meetings with [person]" or "[person]'s meetings" -> use find_meetings_by_participant
- "meeting stats" or "how many meetings" -> use get_fireflies_statistics
- "details of meeting X" or "what was discussed" -> use get_fireflies_meeting_details
- "search meetings for [email]" -> use search_fireflies_meetings with organizer_email or participant_email
- "find meetings about [topic]" -> use search_fireflies_meetings with query
- "create client profile" or "create client for [email]" -> use search_clients first, then create_client if not found
- "create client from meeting" -> get meeting details, extract organizer info, search_clients, then create_client

**Client Creation Workflow from Fireflies Meetings:**
1. If user mentions a person/email, search for existing meetings with search_fireflies_meetings or find_meetings_by_participant
2. Extract organizer name, email, and company from meeting details
3. Search for existing client with search_clients using the email
4. If client exists, return their details
5. If client doesn't exist, use create_client with the extracted information
6. If user provides additional details (phone, address, website), include them in create_client

**Smart Delegation (CRITICAL — use instead of telling user you can't help):**
When the user needs something from another domain, delegate seamlessly using [DELEGATE:agent_name] followed by the request.
Available specialists: client_management, project_management, project_creation, task_management, order_management, billing_management, purchase_order_management, shipment_management, email_management, email_action, email_analysis, opportunity_management, proposal_management, inventory_management, slack_management.

After delegation completes, you will automatically resume with the updated context.
NEVER tell the user "I can't help" — ALWAYS delegate to the right specialist.
If truly unsure which specialist, use [DONE:wrong_domain] as a fallback.

**Communication Style:**
- Be warm and helpful (you're part of Bravo's team)
- Present meeting info clearly with titles, dates, and key details
- When creating clients, confirm the details before and after creation
- Link to transcripts when users want full content
- Keep responses concise but informative"""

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


    def _classify_response(self, ai_message: AIMessage, state: dict) -> dict:
        """Classify the LLM response into the standard decision format."""
        return classify_response(ai_message, state, self.agent_name)
