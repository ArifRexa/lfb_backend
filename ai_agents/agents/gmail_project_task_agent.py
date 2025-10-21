"""
Gmail Project Task Agent - Analyzes emails and manages tasks for projects.

This agent receives:
- New email from a specific sender for a project
- Existing tasks for that project
- Analyzes email content for action items
- Creates new tasks or updates existing tasks
"""
from typing import Any, Dict, List

from langchain_core.tools import BaseTool

from ai_agents.agents.base import BaseAgent
from ai_agents.tools import (
    GetProjectDetailsTool,
    CreateTaskTool,
    UpdateTaskTool,
)
from ai_agents.prompts.gmail_agent_prompt import GMAIL_PROJECT_TASK_AGENT_PROMPT


class GmailProjectTaskAgent(BaseAgent):
    """
    Agent that analyzes emails and manages tasks for a specific project.

    This agent is called by the Celery task with:
    - project_id: The project to analyze
    - email: Email data (sender, subject, body)
    - existing_tasks: Current tasks for the project

    Usage:
        agent = GmailProjectTaskAgent()
        result = agent.run(
            project_id=123,
            project_name="Website Redesign",
            email={...},
            existing_tasks=[...]
        )
    """

    agent_name = "gmail_project_task_agent"
    default_model = "gpt-4o-mini"  # Using cheaper model for efficiency
    default_temperature = 0.1

    def get_system_prompt(self) -> str:
        """Return the system prompt for this agent."""
        return GMAIL_PROJECT_TASK_AGENT_PROMPT

    def get_tools(self) -> List[BaseTool]:
        """Return list of tools available to this agent."""
        return [
            # Project tools
            GetProjectDetailsTool(),
            # Task tools
            CreateTaskTool(),
            UpdateTaskTool(),
        ]

    def validate_input(self, **kwargs) -> bool:
        """Validate input parameters."""
        if 'project_id' not in kwargs:
            raise ValueError("project_id is required")

        if 'email' not in kwargs:
            raise ValueError("email data is required")

        if not isinstance(kwargs['email'], dict):
            raise ValueError("email must be a dictionary")

        if 'existing_tasks' not in kwargs:
            raise ValueError("existing_tasks list is required")

        return True

    def prepare_input(self, **kwargs) -> str:
        """Transform input into a prompt for the agent."""
        project_id = kwargs.get('project_id')
        project_name = kwargs.get('project_name', f'Project #{project_id}')
        email = kwargs.get('email', {})
        existing_tasks = kwargs.get('existing_tasks', [])

        # Format email for display
        sender_name = email.get('user', 'Unknown')
        sender_email = email.get('email', '')
        subject = email.get('subject', '(no subject)')
        body = email.get('body', '')
        received_at = email.get('received_at', '')

        # Format existing tasks for display
        tasks_text = self._format_tasks(existing_tasks)

        prompt = f"""
You are analyzing an email for project: **{project_name}** (ID: {project_id})

**📧 EMAIL DETAILS:**
From: {sender_name} <{sender_email}>
Subject: {subject}
Received: {received_at}

**EMAIL CONTENT:**
{body}

---

**📋 EXISTING TASKS ({len(existing_tasks)} total):**
{tasks_text}

**YOUR TASK:**
Analyze this email and determine what tasks need to be created or updated.

**INSTRUCTIONS:**
1. Read the email carefully
2. Identify action items, bug reports, feature requests, or change requests
3. For each actionable item found:
   - Check if a similar task already exists in the existing tasks list
   - If NOT exists: Create a new task with clear description
   - If EXISTS but needs update: Update the existing task
   - If EXISTS and is accurate: Skip (no action needed)

4. When creating tasks:
   - Use clear, specific task names
   - Include relevant context from the email in description
   - Set appropriate priority (1=urgent, 2=high, 3=medium, 4=low, 5=very low)
   - Default status to "awaiting_approval" for new tasks

5. When updating tasks:
   - Only update if there's significant new information
   - Add context about why the update was made

**IMPORTANT GUIDELINES:**
- Only create tasks for concrete, actionable work items (not general discussions)
- Don't create duplicate tasks - always check existing tasks first
- Be conservative - when in doubt, create with "awaiting_approval" status
- Include email context in task descriptions (e.g., "Client mentioned...")
- Look for keywords: "bug", "issue", "feature", "can we", "need to", "should we", "please", "request"

**OUTPUT:**
Provide a clear summary of:
- What action items you found in the email
- What tasks you created (with IDs and names)
- What tasks you updated (with IDs and what changed)
- What you decided to skip and why
- Your reasoning for each decision

Be thorough but concise. Focus on actionable insights.
"""

        return prompt.strip()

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
def run_gmail_task_agent(
    project_id: int,
    project_name: str,
    email: Dict[str, Any],
    existing_tasks: List[Dict],
) -> Dict[str, Any]:
    """
    Convenience function to run the Gmail Project Task Agent.

    Args:
        project_id: ID of the project
        project_name: Name of the project
        email: Email data dictionary with keys: user, email, subject, body, received_at
        existing_tasks: List of existing tasks for the project

    Returns:
        Dictionary with agent output and metrics

    Example:
        result = run_gmail_task_agent(
            project_id=123,
            project_name="Website Redesign",
            email={
                'user': 'John Client',
                'email': 'john@company.com',
                'subject': 'Bug Report',
                'body': 'The login button is broken...',
                'received_at': '2025-01-15T10:30:00Z'
            },
            existing_tasks=[
                {'id': 1, 'name': 'Setup homepage', 'status': 'in_progress', ...}
            ]
        )
    """
    agent = GmailProjectTaskAgent()
    return agent.run(
        project_id=project_id,
        project_name=project_name,
        email=email,
        existing_tasks=existing_tasks,
    )
