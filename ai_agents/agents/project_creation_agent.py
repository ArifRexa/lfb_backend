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
"""

from langchain_core.messages import AIMessage

from ai_agents.agents.professional_project_manager import ProfessionalProjectManagerAgent


class ProjectCreationAgent:
    """
    Unified wrapper for the conversational project creation agent.

    The inner ProfessionalProjectManagerAgent runs its own tool loop
    (catalog queries are auto-executed). This wrapper translates
    results into the standard decision dict.
    """

    agent_name = "project_creation"

    def __init__(self):
        self._inner = ProfessionalProjectManagerAgent()

    def get_llm_decision(self, user_message: str, state: dict) -> dict:
        """
        Process a user message through the project creation conversation.

        Returns a decision dict compatible with the consumer's tool loop:
        - response_type "done" when the conversation is complete
        - response_type "text" for ongoing conversation
        - tool_calls is always empty (tools handled internally)
        """
        # Build state for inner agent
        agent_state = {
            "messages": list(state.get("messages", [])),
            "user_id": state.get("user_id"),
            "user_name": state.get("user_name"),
            "conversation_complete": state.get("agent_context", {}).get("conversation_complete", False),
            "project_created": state.get("agent_context", {}).get("project_created", False),
            "project_id": state.get("agent_context", {}).get("project_id"),
            "project_code": state.get("agent_context", {}).get("project_code"),
        }

        result = self._inner.process_message(user_message, agent_state)

        # Extract the AI response from result messages
        response_content = ""
        response_messages = result.get("messages", [])
        for msg in reversed(response_messages):
            if isinstance(msg, AIMessage):
                response_content = msg.content
                break
            if hasattr(msg, "content"):
                response_content = msg.content
                break

        if not response_content:
            response_content = "I'm not sure how to respond to that."

        ai_message = AIMessage(content=response_content)

        # Check if the conversation is complete (project created or confirmed)
        conversation_complete = result.get("conversation_complete", False)
        project_created = result.get("project_created", False)
        is_done = conversation_complete or project_created

        # Build updated state with agent context
        updated_state = {
            **state,
            "messages": result.get("messages", state.get("messages", [])),
        }

        decision = {
            "response_type": "done" if is_done else "text",
            "ai_message": ai_message,
            "tool_calls": [],
            "route_to": None,
            "state": updated_state,
            "done": is_done,
            "done_reason": "project_created" if project_created else ("conversation_complete" if conversation_complete else None),
            "done_data": {
                "project_id": result.get("project_id"),
                "project_code": result.get("project_code"),
                "conversation_complete": conversation_complete,
                "project_created": project_created,
            },
        }

        return decision

    def continue_with_tool_results(self, tool_results: list, state: dict) -> dict:
        """
        Not supported - tools are handled internally by the inner agent.

        The consumer should never call this for ProjectCreationAgent.
        """
        raise NotImplementedError(
            "ProjectCreationAgent handles tools internally. "
            "The consumer should not call continue_with_tool_results."
        )

    def get_tool_by_name(self, name: str):
        """
        Returns None - tools are handled internally.

        The consumer should never need to execute tools for this agent.
        """
        return None
