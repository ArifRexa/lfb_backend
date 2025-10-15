"""
Slack Project Task Agent - Analyzes Slack messages and manages tasks for projects.

This agent receives:
- New Slack messages for a specific project
- Existing tasks for that project
- Analyzes conversations for action items
- Creates new tasks or updates existing tasks
"""
from typing import Any, Dict, List

from langchain_core.tools import BaseTool

from ai_agents.agents.base import BaseAgent
from ai_agents.tools import (
    GetProjectDetailsTool,
    CreateTaskTool,
    UpdateTaskTool,
    # UpdateTaskStatusTool,
    SendSlackMessageTool,
)
from ai_agents.prompts import SLACK_PROJECT_TASK_AGENT_PROMPT


class SlackProjectTaskAgent(BaseAgent):
    """
    Agent that analyzes Slack messages and manages tasks for a specific project.

    This agent is called by the Celery task with:
    - project_id: The project to analyze
    - messages: New Slack messages since last fetch
    - existing_tasks: Current tasks for the project

    Usage:
        agent = SlackProjectTaskAgent()
        result = agent.run(
            project_id=123,
            project_name="Website Redesign",
            messages=[...],
            existing_tasks=[...]
        )
    """

    agent_name = "slack_project_task_agent"
    default_model = "gpt-4o-mini"  # Using cheaper model for efficiency
    default_temperature = 0.1

    def get_system_prompt(self) -> str:
        """Return the system prompt for this agent."""
        return SLACK_PROJECT_TASK_AGENT_PROMPT

    def get_tools(self) -> List[BaseTool]:
        """Return list of tools available to this agent."""
        return [
            # Project tools
            GetProjectDetailsTool(),
            # Task tools
            CreateTaskTool(),
            UpdateTaskTool(),
            # UpdateTaskStatusTool(),
            # Slack tools
            SendSlackMessageTool(),
        ]

    def validate_input(self, **kwargs) -> bool:
        """Validate input parameters."""
        if 'project_id' not in kwargs:
            raise ValueError("project_id is required")

        if 'messages' not in kwargs:
            raise ValueError("messages list is required")

        if not isinstance(kwargs['messages'], list):
            raise ValueError("messages must be a list")

        if 'existing_tasks' not in kwargs:
            raise ValueError("existing_tasks list is required")

        return True

    def prepare_input(self, **kwargs) -> str:
        """Transform input into a prompt for the agent."""
        project_id = kwargs.get('project_id')
        project_name = kwargs.get('project_name', f'Project #{project_id}')
        messages = kwargs.get('messages', [])
        existing_tasks = kwargs.get('existing_tasks', [])
        slack_channel_name = kwargs.get('slack_channel_name', 'unknown')

        # Format messages for display
        messages_text = self._format_messages(messages)

        # Format existing tasks for display
        tasks_text = self._format_tasks(existing_tasks)

        prompt = f"""
You are analyzing Slack messages for project: **{project_name}** (ID: {project_id})
Slack channel: #{slack_channel_name}

**📨 NEW MESSAGES ({len(messages)} total):**
{messages_text}

**📋 EXISTING TASKS ({len(existing_tasks)} total):**
{tasks_text}

**YOUR TASK:**
Analyze the Slack messages and determine what tasks need to be created or updated.

**INSTRUCTIONS:**
1. Read through all the messages carefully
2. Identify action items, bug reports, feature requests, or work discussions
3. For each actionable item found:
   - Check if a similar task already exists in the existing tasks list
   - If NOT exists: Create a new task with clear description
   - If EXISTS but needs update: Update the existing task
   - If EXISTS and is accurate: Skip (no action needed)

4. When creating tasks:
   - Use clear, specific task names
   - Include relevant context from the Slack conversation in description
   - Set appropriate priority (1=urgent, 2=high, 3=medium, 4=low, 5=very low)
   - Default status to "awaiting_approval" for new tasks

5. When updating tasks:
   - Only update if there's significant new information
   - Add context about why the update was made
   - Consider status changes if conversation indicates progress

**IMPORTANT GUIDELINES:**
- Only create tasks for concrete, actionable work items (not general discussions)
- Don't create duplicate tasks - always check existing tasks first
- Be conservative - when in doubt, create with "awaiting_approval" status
- Include message context in task descriptions (e.g., "User X mentioned...")
- Look for keywords: "bug", "issue", "feature", "can we", "need to", "should we", "TODO"

**OUTPUT:**
Provide a clear summary of:
- What action items you found in the messages
- What tasks you created (with IDs and names)
- What tasks you updated (with IDs and what changed)
- What you decided to skip and why
- Your reasoning for each decision

Be thorough but concise. Focus on actionable insights.
"""

        return prompt.strip()

    def _format_messages(self, messages: List[Dict]) -> str:
        """Format messages for display in prompt."""
        if not messages:
            return "(No messages)"

        formatted = []
        for i, msg in enumerate(messages, 1):
            user = msg.get('user', 'Unknown')
            text = msg.get('text', '(no text)')
            is_thread = msg.get('is_thread_reply', False)
            thread_marker = "  ↳ " if is_thread else ""

            formatted.append(f"{i}. {thread_marker}**{user}**: {text}")

        return "\n".join(formatted)

    def _format_tasks(self, tasks: List[Dict]) -> str:
        """Format existing tasks for display in prompt."""
        if not tasks:
            return "(No existing tasks)"

        formatted = []
        for task in tasks:
            task_id = task.get('id')
            name = task.get('name', 'Untitled')
            status = task.get('status', 'unknown')
            priority = task.get('priority', 3)
            ai_generated = task.get('is_ai_generated', False)

            ai_badge = " 🤖" if ai_generated else ""
            formatted.append(
                f"- [ID: {task_id}] {name} "
                f"(Status: {status}, Priority: {priority}){ai_badge}"
            )

        return "\n".join(formatted)


# Convenience function for testing
def run_slack_task_agent(
    project_id: int,
    project_name: str,
    messages: List[Dict],
    existing_tasks: List[Dict],
    slack_channel_name: str = "unknown"
) -> Dict[str, Any]:
    """
    Convenience function to run the Slack Project Task Agent.

    Args:
        project_id: ID of the project
        project_name: Name of the project
        messages: List of new Slack messages
        existing_tasks: List of existing tasks for the project
        slack_channel_name: Name of the Slack channel

    Returns:
        Dictionary with agent output and metrics

    Example:
        result = run_slack_task_agent(
            project_id=123,
            project_name="Website Redesign",
            messages=[
                {'user': 'John', 'text': 'We need to fix the login bug', ...},
                {'user': 'Sarah', 'text': 'Can we add dark mode?', ...}
            ],
            existing_tasks=[
                {'id': 1, 'name': 'Setup homepage', 'status': 'in_progress', ...}
            ]
        )
    """
    agent = SlackProjectTaskAgent()
    return agent.run(
        project_id=project_id,
        project_name=project_name,
        messages=messages,
        existing_tasks=existing_tasks,
        slack_channel_name=slack_channel_name,
    )
