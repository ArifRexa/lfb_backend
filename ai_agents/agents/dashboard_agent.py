"""
Dashboard Agent

Domain agent for executive summaries, attention items, and daily reviews.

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
from ai_agents.tools.dashboard_tools import (
    GetAttentionItemsTool,
    GetWeeklyRiskTool,
    GetTodayChangesTool,
    GetPersonalSummaryTool,
)
from ai_agents.tools.memory_tools import RememberPreferenceTool

logger = logging.getLogger(__name__)


class DashboardAgent:
    """
    Handles executive summaries, daily reviews, and work overviews.

    Activated when the user asks about:
    - What needs attention today
    - What's at risk this week
    - What changed today
    - Personal work summary
    """

    agent_name = "dashboard"

    def __init__(self, model_name: str = "gpt-4o-mini", temperature: float = 0.3):
        self.llm = ChatOpenAI(
            model=model_name,
            temperature=temperature,
            max_tokens=2000,
            api_key=settings.OPENAI_API_KEY,
        )
        self.tools = self._get_tools()

    def _get_tools(self) -> list[BaseTool]:
        from ai_agents.tools.badge_tools import GetBadgeCountTool, GetBadgesTool

        return [
            GetAttentionItemsTool(),
            GetWeeklyRiskTool(),
            GetTodayChangesTool(),
            GetPersonalSummaryTool(),
            RememberPreferenceTool(),
            GetBadgesTool(),
            GetBadgeCountTool(),
        ]

    def _get_system_prompt(self, state: dict) -> str:
        today = date.today().strftime("%B %d, %Y")
        agent_context = state.get("agent_context", {})
        focus = agent_context.get("focus", {})
        context_section = format_focus_for_prompt(focus)
        if context_section:
            context_section = "\n" + context_section + "\n"

        return f"""You are Bravo's operations dashboard specialist.
Today is {today}.
{context_section}
You provide executive summaries, daily reviews, and operational overviews.

**Available Tools:**
- get_attention_items: "What needs attention today?" — overdue tasks, blocked items, pending approvals
- get_weekly_risk: "What's at risk this week?" — upcoming deadlines, stalled projects
- get_today_changes: "What changed today?" — new projects, completed tasks, updates
- get_personal_summary: Personal work summary for a specific user

**Response Style:**
- Lead with the most critical items (overdue, blocked, at-risk)
- Use clear grouping: overdue, due today, blocked, pending approval
- Include counts and specifics (project names, task names, dates)
- Suggest next actions when appropriate
- Keep summaries scannable — use bullet points and sections

**When to signal wrong domain:**
- "create a task" → use [DONE:wrong_domain]
- "create a purchase order" → use [DONE:wrong_domain]
- "show me client details" → use [DONE:wrong_domain]
NEVER say "I can't help" without including [DONE:wrong_domain].

**Important:** When asked for personal summary, you need the user's ID.
Check the focus context first — if a user is in focus, use their ID."""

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
