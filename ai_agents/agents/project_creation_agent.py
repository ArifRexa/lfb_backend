"""
Project Creation Agent

Wrapper around ProfessionalProjectManagerAgent that conforms to the
unified agent contract (get_llm_decision / continue_with_tool_results / get_tool_by_name).

This agent handles multi-turn conversational project creation. It delegates
all LLM interaction to the inner ProfessionalProjectManagerAgent graph,
then translates the result into the standard decision format.

Since the inner agent uses its own LangGraph with ToolNode (catalog tools
are read-only and auto-executed internally), the consumer never needs to
execute tools for this agent.

Additionally, this agent supports delegation via `route_to_agent` so it can
hand off to other specialists (e.g., fireflies to fetch meeting data,
task_management for follow-up task creation) when the user asks for things
outside project creation scope.
"""

import logging

from langchain_core.messages import AIMessage

from ai_agents.agents.professional_project_manager import ProfessionalProjectManagerAgent
from ai_agents.agents.delegation_mixin import classify_response
from ai_agents.tools.agent_handoff import get_handoff_tools_for_agent

logger = logging.getLogger(__name__)


class ProjectCreationAgent:
    """
    Unified wrapper for the conversational project creation agent.

    The inner ProfessionalProjectManagerAgent runs its own tool loop
    (catalog queries are auto-executed). This wrapper translates
    results into the standard decision dict.

    Delegation support:
    - route_to_agent tool is available for delegating to other agents
    - If the inner agent calls route_to_agent, we detect the _handoff
      sentinel and return it to the orchestrator
    - After project creation, follow-up requests are delegated appropriately
    """

    agent_name = "project_creation"

    def __init__(self):
        self._inner = ProfessionalProjectManagerAgent()
        self._delegation_tools = get_handoff_tools_for_agent(self.agent_name)

    def get_llm_decision(self, user_message: str, state: dict) -> dict:
        """
        Process a user message through the project creation conversation.

        Returns a decision dict compatible with the consumer's tool loop:
        - response_type "done" when the conversation is complete
        - response_type "text" for ongoing conversation
        - tool_calls if the inner agent called route_to_agent (delegation)
        """
        agent_context = state.get("agent_context") or {}

        # Only pass messages from the intake conversation itself. Prior messages
        # from other agents (e.g. client_portal intro) would confuse the project
        # manager LLM into thinking a project has already been confirmed.
        intake_start_idx = agent_context.get("intake_start_idx", 0)
        intake_messages = list(state.get("messages", []))[intake_start_idx:]

        # Build state for inner agent
        agent_state = {
            "messages": intake_messages,
            "user_id": state.get("user_id"),
            "user_name": state.get("user_name"),
            "conversation_complete": agent_context.get("conversation_complete", False),
            "project_created": agent_context.get("project_created", False),
            "project_id": agent_context.get("project_id"),
            "project_code": agent_context.get("project_code"),
        }

        result = self._inner.process_message(user_message, agent_state)

        logger.debug(
            "Inner agent result: conversation_complete=%s, project_created=%s",
            result.get("conversation_complete"),
            result.get("project_created"),
        )

        # Extract the AI response from result messages
        response_content = ""
        response_messages = result.get("messages", [])
        tool_calls_from_inner = []
        for msg in reversed(response_messages):
            if isinstance(msg, AIMessage):
                response_content = msg.content
                # Check if the inner agent made tool calls (e.g., route_to_agent)
                if hasattr(msg, "tool_calls") and msg.tool_calls:
                    tool_calls_from_inner = msg.tool_calls
                break
            if hasattr(msg, "content"):
                response_content = msg.content
                break

        if not response_content:
            response_content = "I'm not sure how to respond to that."

        ai_message = AIMessage(content=response_content)

        # Check if the inner agent called route_to_agent (delegation)
        if tool_calls_from_inner:
            # The inner agent wants to delegate to another agent
            return {
                "response_type": "tool_calls",
                "ai_message": ai_message,
                "tool_calls": tool_calls_from_inner,
                "route_to": None,
                "state": {
                    **state,
                    "messages": result.get("messages", state.get("messages", [])),
                },
                "done": False,
                "done_reason": None,
                "done_data": {},
            }

        # Check if the conversation is complete (project created or confirmed)
        conversation_complete = result.get("conversation_complete", False)
        project_created = result.get("project_created", False)
        is_done = conversation_complete or project_created

        # Build updated state with agent context
        updated_state = {
            **state,
            "messages": result.get("messages", state.get("messages", [])),
        }

        logger.info(
            "Decision: is_done=%s, conversation_complete=%s, project_created=%s",
            is_done, conversation_complete, project_created,
        )

        # When the conversation is complete, return "done" directly so the
        # engine triggers _handle_agent_done → _create_project_from_conversation.
        # classify_response must NOT overwrite this — it doesn't understand
        # READY_TO_CREATE_PROJECT and would downgrade the decision to "text",
        # silently skipping project creation.
        if is_done:
            return {
                "response_type": "done",
                "ai_message": ai_message,
                "tool_calls": [],
                "route_to": None,
                "state": updated_state,
                "done": True,
                "done_reason": "conversation_complete",
                "done_data": {
                    "project_id": result.get("project_id"),
                    "project_code": result.get("project_code"),
                    "conversation_complete": conversation_complete,
                    "project_created": project_created,
                },
            }

        # Not done yet — use classify_response as a safety net for delegation
        # detection (e.g. user asks something out-of-scope mid-conversation).
        decision = classify_response(ai_message, updated_state, self.agent_name)
        if not decision.get("done_data"):
            decision["done_data"] = {
                "conversation_complete": False,
                "project_created": False,
            }

        return decision

    def continue_with_tool_results(self, tool_results: list, state: dict) -> dict:
        """
        Handle tool results after the inner agent called route_to_agent.

        The orchestrator executes the handoff tool (route_to_agent), returns
        the _handoff sentinel here. We pass it back to the orchestrator.
        """
        # tool_results contain the executed route_to_agent result
        for tool_msg in tool_results:
            import json
            content = tool_msg.content if hasattr(tool_msg, "content") else ""
            if isinstance(content, str):
                try:
                    data = json.loads(content)
                except (json.JSONDecodeError, TypeError):
                    data = {}
            elif isinstance(content, dict):
                data = content
            else:
                data = {}

            if data.get("_handoff"):
                # The route_to_agent was executed — return a "done" with
                # delegation info so the orchestrator can push/pop the stack.
                return {
                    "response_type": "done",
                    "ai_message": AIMessage(content=""),
                    "tool_calls": [],
                    "route_to": None,
                    "state": state,
                    "done": True,
                    "done_reason": "delegate",
                    "done_data": {
                        "delegate_to": data.get("target_agent"),
                        "context": data.get("context", ""),
                    },
                }

        # If tool results are not a handoff, fall back to re-processing
        updated_state = {**state, "messages": list(state.get("messages", []))}
        updated_state["messages"].extend(tool_results)

        # Re-run the inner agent with the updated messages
        agent_state = {
            "messages": updated_state["messages"],
            "user_id": state.get("user_id"),
            "user_name": state.get("user_name"),
            "conversation_complete": state.get("agent_context", {}).get("conversation_complete", False),
            "project_created": state.get("agent_context", {}).get("project_created", False),
            "project_id": state.get("agent_context", {}).get("project_id"),
            "project_code": state.get("agent_context", {}).get("project_code"),
        }

        result = self._inner.process_message("", agent_state)

        response_content = ""
        for msg in reversed(result.get("messages", [])):
            if isinstance(msg, AIMessage):
                response_content = msg.content
                break
            if hasattr(msg, "content"):
                response_content = msg.content
                break

        if not response_content:
            response_content = "I'm not sure how to respond to that."

        ai_message = AIMessage(content=response_content)
        conversation_complete = result.get("conversation_complete", False)
        project_created = result.get("project_created", False)
        is_done = conversation_complete or project_created

        return {
            "response_type": "done" if is_done else "text",
            "ai_message": ai_message,
            "tool_calls": [],
            "route_to": None,
            "state": {**state, "messages": result.get("messages", state.get("messages", []))},
            "done": is_done,
            "done_reason": "project_created" if project_created else ("conversation_complete" if conversation_complete else None),
            "done_data": {
                "project_id": result.get("project_id"),
                "project_code": result.get("project_code"),
                "conversation_complete": conversation_complete,
                "project_created": project_created,
            },
        }

    def get_tool_by_name(self, name: str):
        """
        Check delegation tools first, then inner agent tools.
        """
        for tool in self._delegation_tools:
            if tool.name == name:
                return tool
        return self._inner.get_tool_by_name(name)
