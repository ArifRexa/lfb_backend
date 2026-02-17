"""
Task Generator Agent Wrapper

Wrapper around ProjectTaskGeneratorAgent that conforms to the unified
agent contract (get_llm_decision / continue_with_tool_results / get_tool_by_name).

This is a one-shot agent: it extracts project_id from the agent context,
runs the task generator, and immediately returns done=True.

The inner agent runs its own tool loop (create_task calls are auto-executed
by the LangChain agent internally), so the consumer never executes tools
for this agent.
"""

from langchain_core.messages import AIMessage

from ai_agents.agents.project_task_generator_agent import ProjectTaskGeneratorAgent


class TaskGeneratorAgentWrapper:
    """
    Unified wrapper for the one-shot task generator agent.

    Always returns done=True after execution since task generation
    is a single operation, not a multi-turn conversation.
    """

    agent_name = "task_generator"

    def __init__(self):
        self._inner = ProjectTaskGeneratorAgent()

    def get_llm_decision(self, user_message: str, state: dict) -> dict:
        """
        Generate tasks for a project (one-shot execution).

        Extracts project_id from agent_context and runs the generator.
        Always returns done=True.
        """
        agent_context = state.get("agent_context", {})
        project_id = agent_context.get("project_id")

        # Check focus context (set by previous agents like project_management)
        if not project_id:
            focus = agent_context.get("focus", {})
            project_focus = focus.get("project", {})
            if project_focus.get("id"):
                project_id = project_focus["id"]

        # Try to find project_id from the user message or recent context
        if not project_id:
            project_id = self._find_project_id(user_message, state)

        if not project_id:
            ai_message = AIMessage(content=(
                "I couldn't identify which project you're referring to. "
                "Could you please specify the project name or code?\n\n"
                "For example:\n"
                "- \"Generate tasks for project T-shirt Order\"\n"
                "- \"Create tasks for project C001\""
            ))
            return {
                "response_type": "done",
                "ai_message": ai_message,
                "tool_calls": [],
                "route_to": None,
                "state": state,
                "done": True,
                "done_reason": "missing_project_id",
                "done_data": {},
            }

        # Run the task generator
        result = self._inner.run(project_id=project_id)

        if result.get("success"):
            output = result.get("output", "Tasks have been created successfully.")
            metrics = result.get("metrics", {})
            tasks_created = metrics.get("tasks_created", 0)
            response_content = f"{output}\n\nCreated {tasks_created} tasks for the project."
        else:
            response_content = (
                f"I encountered an issue while creating tasks: "
                f"{result.get('error', 'Unknown error')}"
            )

        ai_message = AIMessage(content=response_content)

        return {
            "response_type": "done",
            "ai_message": ai_message,
            "tool_calls": [],
            "route_to": None,
            "state": state,
            "done": True,
            "done_reason": "tasks_generated",
            "done_data": {
                "project_id": project_id,
                "tasks_created": result.get("metrics", {}).get("tasks_created", 0),
                "success": result.get("success", False),
            },
        }

    def continue_with_tool_results(self, tool_results: list, state: dict) -> dict:
        """
        Not supported - tools are handled internally by the inner agent.
        """
        raise NotImplementedError(
            "TaskGeneratorAgentWrapper handles tools internally. "
            "The consumer should not call continue_with_tool_results."
        )

    def get_tool_by_name(self, name: str):
        """Returns None - tools are handled internally."""
        return None

    def _find_project_id(self, user_message: str, state: dict) -> int | None:
        """
        Try to find a project_id from focus context, tool results in
        message history, or by searching.
        """
        import json
        from langchain_core.messages import ToolMessage, HumanMessage

        messages = state.get("messages", [])

        # Check recent tool message results for project data
        for msg in reversed(messages):
            if isinstance(msg, ToolMessage):
                content = msg.content if hasattr(msg, "content") else ""
                try:
                    if isinstance(content, str) and content.strip().startswith("{"):
                        data = json.loads(content)
                        if "projects" in data and data["projects"]:
                            return data["projects"][0].get("id")
                        elif "id" in data and "name" in data:
                            return data.get("id")
                except (json.JSONDecodeError, TypeError):
                    pass

        # Try searching for project mentioned in the user message
        try:
            from ai_agents.tools import SearchProjectsTool
            search_tool = SearchProjectsTool()

            # Clean the search term
            clean_term = user_message
            for word in ["create", "generate", "tasks", "task", "breakdown", "break", "down", "for", "project", "bulk"]:
                clean_term = clean_term.replace(word, "")
            clean_term = clean_term.strip()

            if len(clean_term) > 3:
                search_results = search_tool._run(clean_term)
                if search_results and isinstance(search_results, dict):
                    projects = search_results.get("projects", [])
                    if projects:
                        return projects[0].get("id")
        except Exception:
            pass

        return None
