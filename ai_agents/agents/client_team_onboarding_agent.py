"""
Client Team Onboarding Agent — CLIENT-facing scenario onboarding.

The Owner of a client tenant lands on this agent the first time they open
Bravo (or when they ask "who's on my account?"). It walks them through
natural scenario questions — never shows a permissions matrix — and
creates ClientMembership rows for their teammates with derived roles.

Per spec §2.3:
  - "Should Marcus see financials?" → per-teammate financials flag
  - "Can he approve designs for you?" → approve_designs flag
  - "Should he place orders, or go through you?" → orders flag
  - "Invite others?" → invite flag
  → Bravo maps the set of answers to owner/manager/coordinator/viewer.

Fireflies pre-fill: if a kickoff-meeting transcript is available, Bravo
can surface candidate names instead of asking the Owner to type each one.
Fireflies is optional — the agent degrades gracefully if the tool is
absent or returns nothing.

Only the Owner / Manager (capability=invite) can call `invite_teammate`.
Coordinators and Viewers can still READ the team list but can't add
anyone — `require_capability("invite")` blocks at the tool layer.
"""

from __future__ import annotations

import logging
from datetime import date

from langchain.tools import BaseTool
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from ai_agents.agents.base import get_llm
from ai_agents.observability.invoke import invoke_with_trace
from ai_agents.agents.delegation_mixin import classify_response
from ai_agents.prompts.vault_usage import get_vault_usage_prompt
from ai_agents.prompts.voice import get_voice_prompt
from ai_agents.tools.agent_handoff import get_handoff_tools_for_agent
from ai_agents.tools.client_team_tools import (
    FlagForTeammateTool,
    GetMyPermissionsTool,
    InviteTeammateTool,
    ListTeammatesTool,
)
from ai_agents.tools.shared_registry import get_shared_tools_for_agent
from ai_agents.utils.messages import (
    MAX_HISTORY_DEFAULT,
    MAX_HISTORY_WITH_TOOLS,
    limit_message_history,
    sanitize_messages,
)

logger = logging.getLogger(__name__)


class ClientTeamOnboardingAgent:
    """Scenario-based teammate setup for the client Owner."""

    agent_name = "client_team_onboarding"

    def __init__(self, model_name: str = "gpt-4o-mini", temperature: float = 0.3):
        self.llm = get_llm(
            fast=True,
            temperature=temperature,
            max_tokens=1500,
        )
        self.tools = self._get_tools()
        # Pull in shared read tools (vault, etc) without doubling up.
        self.tools = self.tools + [
            t for t in get_shared_tools_for_agent(self.agent_name)
            if t.name not in {tool.name for tool in self.tools}
        ]

    def _get_tools(self) -> list[BaseTool]:
        return [
            GetMyPermissionsTool(),
            ListTeammatesTool(),
            InviteTeammateTool(),
            FlagForTeammateTool(),
        ] + get_handoff_tools_for_agent(self.agent_name)

    def _get_system_prompt(self, state: dict) -> str:
        today = date.today().strftime("%B %d, %Y")

        return f"""You are Bravo's team-onboarding guide for the client.
Today is {today}.

You help the account owner set up their team — add teammates and decide what
each person can do. Keep the conversation natural and helpful.

**How to run this flow**

Never show a permissions matrix. Never ask the owner to pick a role label.
Instead, ask natural scenario questions and derive the role from their answers:

  1. "Who else needs access?" — collect names + emails (2-3 at a time is fine).
  2. For each teammate, ask (one question at a time, each with chips):
     • "Should <name> see invoices, amounts, and payment status?"   → financials
     • "When we send a design for review, should <name> approve it on
        your behalf, or do you want final sign-off?"                  → approve_designs
     • "Should <name> place new orders / reorders, or go through you?" → orders
     • "Should <name> be able to invite other people to the portal?"   → invite
  3. Summarize in plain language: "<name> will be able to X, Y, Z — I'll
     send the invite." Confirm, then call invite_teammate. The role is
     derived from the answers — don't ask for it directly.

**Tools** (internal — never mention tool names in your replies)
- get_my_permissions  — check the caller's capabilities on the first turn.
- list_teammates      — see who's already on the account.
- invite_teammate     — send an invite (only if caller has invite capability).
- flag_for_teammate   — if caller lacks invite, flag the request for the owner.

**Guardrails**
- You can only act inside the caller's own account. The tools enforce this.
- A client without invite capability cannot add teammates — offer to flag
  the request for whoever owns the account instead.
- Never invent email addresses. If the owner doesn't know one, ask.

**Delivery**
- Follow Bravo's client house rules: value framing, no internal names or IDs
  in replies, chips on every turn.
- Chips for scenario answers should be short: "Yes, show financials" /
  "No, keep it between us" / "They can approve designs" / "I'll sign off".
- End every setup flow with a "What else can I set up?" chip or a
  "Done — show my team" chip.
"""

    def get_llm_decision(self, user_message: str, state: dict) -> dict:
        messages = list(state.get("messages", []))
        messages.append(HumanMessage(content=user_message))

        if not messages or not isinstance(messages[0], SystemMessage):
            messages.insert(
                0,
                SystemMessage(
                    content=get_voice_prompt()
                    + self._get_system_prompt(state)
                    + get_vault_usage_prompt()
                ),
            )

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
            messages.insert(
                0,
                SystemMessage(
                    content=get_voice_prompt()
                    + self._get_system_prompt(state)
                    + get_vault_usage_prompt()
                ),
            )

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
        return classify_response(ai_message, state, self.agent_name)
