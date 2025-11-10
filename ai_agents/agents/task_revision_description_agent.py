"""
Task Revision Description Generator Agent - Generates comprehensive revision descriptions
based on client and management comments.

This is a simple agent that takes formatted data and generates a description without tool calls.
"""
from typing import Any, Dict
from langchain_openai import ChatOpenAI
from django.conf import settings

from ai_agents.prompts import TASK_REVISION_DESCRIPTION_PROMPT


class TaskRevisionDescriptionAgent:
    """
    Simple agent that generates comprehensive task revision descriptions.

    This agent does NOT use tools - it receives pre-formatted data and generates
    a description based on that data.

    Usage:
        agent = TaskRevisionDescriptionAgent()
        result = agent.generate_description(
            task_name="Design homepage",
            project_name="Company Website",
            original_description="Create homepage design",
            comments_data={
                'client_comments': [...],
                'management_comments': [...]
            }
        )
    """

    def __init__(self, model_name: str = "gpt-4o-mini", temperature: float = 0.3):
        """
        Initialize the agent.

        Args:
            model_name: OpenAI model to use (default: gpt-4o-mini for cost efficiency)
            temperature: Temperature for LLM (default: 0.3 for balanced creativity/consistency)
        """
        self.model_name = model_name
        self.temperature = temperature
        self.llm = self._create_llm()

    def _create_llm(self) -> ChatOpenAI:
        """Create ChatOpenAI instance."""
        api_key = getattr(settings, "OPENAI_API_KEY", None)
        if not api_key:
            raise ValueError(
                "OPENAI_API_KEY not found in settings. "
                "Add it to your .env file: OPENAI_API_KEY='sk-proj-...'"
            )

        return ChatOpenAI(
            model=self.model_name,
            temperature=self.temperature,
            max_tokens=2000,  # Reasonable limit for description
            api_key=api_key,
        )

    def generate_description(
        self,
        task_name: str,
        project_name: str,
        project_type: str,
        project_brief: str,
        original_description: str,
        current_revision_description: str,
        comments_data: Dict[str, Any]
    ) -> Dict[str, Any]:
        """
        Generate a comprehensive revision description based on comments.

        Args:
            task_name: Name of the task being revised
            project_name: Name of the project this task belongs to
            project_type: Type/domain of the project (e.g., design, development)
            project_brief: Project brief with overall project context
            original_description: Original task description (from parent task)
            current_revision_description: Current revision's description
            comments_data: Dictionary containing client_comments and management_comments

        Returns:
            Dictionary with:
            {
                'success': True/False,
                'description': 'Generated revision description...',
                'error': 'Error message if failed'
            }
        """
        try:
            # Format the input data for the AI
            user_prompt = self._format_input(
                task_name,
                project_name,
                project_type,
                project_brief,
                original_description,
                current_revision_description,
                comments_data
            )

            # Create messages
            messages = [
                {"role": "system", "content": TASK_REVISION_DESCRIPTION_PROMPT},
                {"role": "user", "content": user_prompt}
            ]

            # Get AI response
            response = self.llm.invoke(messages)
            description = response.content.strip()

            return {
                "success": True,
                "description": description
            }

        except Exception as e:
            return {
                "success": False,
                "error": str(e),
                "description": None
            }

    def _format_input(
        self,
        task_name: str,
        project_name: str,
        project_type: str,
        project_brief: str,
        original_description: str,
        current_revision_description: str,
        comments_data: Dict[str, Any]
    ) -> str:
        """Format input data into a prompt for the AI."""

        # Get revision history
        revision_history = comments_data.get('revision_history', [])

        # Format revision history section
        revision_section = ""
        if revision_history:
            revision_section = "**REVISION HISTORY:**\n"
            for rev in revision_history:
                revision_section += f"\nRevision {rev['number']}: {rev['name']}\n"
                revision_section += f"Description: {rev['description']}\n"
            revision_section += "\n---\n\n"

        # Format client comments
        client_comments = comments_data.get('client_comments', [])
        client_section = ""
        if client_comments:
            client_section = "**CLIENT COMMENTS (on latest revision/task):**\n"
            for i, comment in enumerate(client_comments, 1):
                author = comment.get('author', 'Client')
                content = comment.get('comment', '')
                created = comment.get('created_at', '')
                client_section += f"{i}. [{author}] ({created}):\n   {content}\n\n"
        else:
            client_section = "**CLIENT COMMENTS:**\nNo client comments yet.\n\n"

        # Format management comments
        management_comments = comments_data.get('management_comments', [])
        mgmt_section = ""
        if management_comments:
            mgmt_section = "**MANAGEMENT/TEAM COMMENTS (on latest revision/task):**\n"
            for i, comment in enumerate(management_comments, 1):
                author = comment.get('author', 'Management')
                content = comment.get('comment', '')
                created = comment.get('created_at', '')
                mgmt_section += f"{i}. [{author}] ({created}):\n   {content}\n\n"
        else:
            mgmt_section = "**MANAGEMENT/TEAM COMMENTS:**\nNo management comments yet.\n\n"

        prompt = f"""
**PROJECT CONTEXT:**

Project Name: {project_name}
Project Type: {project_type}

Project Brief:
{project_brief if project_brief else "No project brief provided."}

---

**ORIGINAL TASK:**
Task Name: {task_name}
Description:
{original_description if original_description else "No original description provided."}

---

{revision_section}

{client_section}

{mgmt_section}

---

**YOUR TASK:**
Based on ALL the information above (original task, revision history, and comments), create a comprehensive description for the NEXT revision.

This description should:
- Address what client and management are asking for in their comments
- Consider all previous revision attempts and their descriptions
- Reference the original task and project context
- Be specific, precise, and actionable for the team
- Help create the next revision that meets all expectations
"""

        return prompt.strip()


# Convenience function for easy usage
def generate_revision_description(
    task_id: int,
    model_name: str = None
) -> Dict[str, Any]:
    """
    Convenience function to generate revision description for a task.

    This function:
    1. Retrieves the task and checks if it has revisions
    2. If no revisions: Uses task description + task comments
    3. If has revisions: Uses task description + ALL revision descriptions + LATEST revision comments
    4. Calls the AI agent to generate the NEXT revision description
    5. Returns the result

    Args:
        task_id: ID of the Task (parent task)
        model_name: Optional OpenAI model name (default: gpt-4o-mini)

    Returns:
        Dictionary with:
        {
            'success': True/False,
            'description': 'Generated revision description...',
            'error': 'Error message if failed',
            'task_id': int,
            'task_name': str,
            'project_name': str,
            'has_revisions': bool,
            'revision_count': int
        }

    Example:
        result = generate_revision_description(task_id=123)
        if result['success']:
            print(result['description'])
        else:
            print(f"Error: {result['error']}")
    """
    from project.models import Task, TaskRevision, TaskComment
    from user.constants import UserRoleChoices

    try:
        # Get the task with related data
        task = Task.objects.select_related('project').get(id=task_id)

        # Get project information
        project = task.project
        project_type = project.work_type if project.work_type else "general"
        project_brief = project.brief if project.brief else ""
        # Follow the revision chain to get ALL nested revisions in order
        def get_revision_chain(start_task):
            """
            Follow the parent_version chain to get all revisions in chronological order.

            Example:
            Task → Revision 1 → Revision 2 → Revision 3

            Returns: [Revision 1, Revision 2, Revision 3]
            """
            chain = []
            current = start_task

            while True:
                # Get the next revision in the chain (where parent_version = current)
                next_revision = Task.objects.filter(parent_version=current).first()
                if not next_revision:
                    break
                chain.append(next_revision)
                current = next_revision

            return chain

        # Get complete revision chain
        revision_chain = get_revision_chain(task)

        has_revisions = len(revision_chain) > 0
        revision_count = len(revision_chain)

        # Initialize variables
        client_comments = []
        management_comments = []
        revision_history = []

        if not has_revisions:
            comments = TaskComment.objects.filter(
                task=task
            ).select_related('created_by').order_by('created_at')
        else:
            for i, revision in enumerate(revision_chain, 1):
                revision_history.append({
                    'number': i,
                    'name': revision.name,
                    'description': revision.description
                })

            latest_revision = revision_chain[-1]

            comments = TaskComment.objects.filter(
                task=latest_revision
            ).select_related('created_by').order_by('created_at')

        # Separate comments by author role
        for comment in comments:
            comment_data = {
                'author': comment.created_by.name if comment.created_by else 'Unknown',
                'comment': comment.comment,
                'created_at': comment.created_at.strftime('%Y-%m-%d %H:%M')
            }

            # Categorize by user role
            if comment.created_by and comment.created_by.role == UserRoleChoices.CLIENT:
                client_comments.append(comment_data)
            else:
                management_comments.append(comment_data)

        # print(f"Generating revision description for task {task.name}... \n revision_history: {revision_history} \n client_comments: {client_comments} \n management_comments: {management_comments}")

        # Create agent and generate description
        agent = TaskRevisionDescriptionAgent(model_name=model_name or "gpt-4o-mini")

        result = agent.generate_description(
            task_name=task.name,
            project_name=project.name,
            project_type=project_type,
            project_brief=project_brief,
            original_description=task.description,
            current_revision_description="",  # Not used in new logic
            comments_data={
                'client_comments': client_comments,
                'management_comments': management_comments,
                'revision_history': revision_history  # Pass revision history
            }
        )

        # Add context to result
        result['task_id'] = task_id
        result['task_name'] = task.name
        result['project_name'] = project.name
        result['has_revisions'] = has_revisions
        result['revision_count'] = revision_count

        return result

    except Task.DoesNotExist:
        return {
            'success': False,
            'error': f'Task with ID {task_id} not found',
            'description': None
        }
    except Exception as e:
        return {
            'success': False,
            'error': str(e),
            'description': None
        }
