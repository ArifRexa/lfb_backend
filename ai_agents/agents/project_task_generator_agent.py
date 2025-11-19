"""
Project Task Generator Agent - Template-based task generation for projects.

This agent:
1. Fetches project details
2. Selects appropriate task template based on work_type
3. Generates main tasks with dependencies
4. Creates subtasks for complex tasks
5. Returns structured task breakdown
"""
from typing import Any, Dict, List

from langchain_core.tools import BaseTool

from ai_agents.agents.base import BaseAgent
from ai_agents.tools import (
    GetProjectDetailsTool,
    CreateTaskTool,
)
from ai_agents.task_templates import get_template_for_project, fill_template_with_project_data


class ProjectTaskGeneratorAgent(BaseAgent):
    """
    Agent that generates tasks from templates based on project work_type.

    This agent uses pre-defined task templates to ensure consistent,
    domain-specific task breakdowns.

    Usage:
        agent = ProjectTaskGeneratorAgent()
        result = agent.run(project_id=123)
    """

    agent_name = "project_task_generator_agent"
    default_model = "gpt-4o-mini"
    default_temperature = 0.1  # Low temperature for consistent task generation
    default_max_tokens = 4000

    def get_system_prompt(self) -> str:
        """Return minimal system prompt - templates handle most logic."""
        return """You are a task generation assistant that creates project tasks from templates.

Your job is simple:
1. Get project details
2. Use the provided template to generate tasks
3. Call create_task for each task in the template
4. Set up dependencies between tasks

Be systematic and thorough.
*Note:*
- For the description of the each task generate the html format (inside the <p> tags). It will help to identify actionable items.
"""

    def get_tools(self) -> List[BaseTool]:
        """Return list of tools available to this agent."""
        return [
            GetProjectDetailsTool(),
            CreateTaskTool(),
        ]

    def validate_input(self, **kwargs) -> bool:
        """Validate input parameters."""
        if 'project_id' not in kwargs:
            raise ValueError("project_id is required")

        project_id = kwargs['project_id']
        if not isinstance(project_id, int) or project_id <= 0:
            raise ValueError("project_id must be a positive integer")

        return True

    def run(self, **kwargs) -> Dict[str, Any]:
        """
        Generate tasks for a project using template-based approach.

        This overrides the base run() method to use templates directly
        instead of relying entirely on LLM generation.

        Args:
            project_id: ID of the project

        Returns:
            Dictionary with success status, created tasks, and summary
        """
        project_id = kwargs.get('project_id')

        try:
            # 1. Get project details
            project_tool = GetProjectDetailsTool()
            project_details = project_tool._run(project_id)

            if 'error' in project_details:
                return {
                    'success': False,
                    'error': project_details['error']
                }

            # 2. Select appropriate template
            template = get_template_for_project(project_details)

            # 3. Fill template with project data
            filled_template = fill_template_with_project_data(template, project_details)

            # 4. Create tasks from template
            created_tasks = []
            task_id_mapping = {}  # order -> actual task_id

            create_tool = CreateTaskTool()

            for main_task_template in filled_template['main_tasks']:
                # Determine dependency task ID
                depends_on_task_id = None
                if main_task_template.get('depends_on_order'):
                    depends_on_task_id = task_id_mapping.get(
                        main_task_template['depends_on_order']
                    )

                # Create main task
                task_result = create_tool._run(
                    project_id=project_id,
                    name=main_task_template['name'],
                    description=main_task_template.get('description', ''),
                    priority=main_task_template.get('priority', 3),
                    status="awaiting_approval",
                    depends_on_task_id=depends_on_task_id,
                    dependent_status=main_task_template.get('dependent_status', 'completed')
                )

                if task_result.get('success'):
                    main_task_id = task_result['task_id']
                    task_id_mapping[main_task_template['order']] = main_task_id
                    created_tasks.append(task_result)

                    # Create subtasks if any
                    for subtask_template in main_task_template.get('subtasks', []):
                        subtask_result = create_tool._run(
                            project_id=project_id,
                            name=subtask_template['name'],
                            description=subtask_template.get('description', ''),
                            priority=subtask_template.get('priority', 3),
                            status="awaiting_approval",
                            parent_task_id=main_task_id  # This is a subtask!
                        )

                        if subtask_result.get('success'):
                            created_tasks.append(subtask_result)
                else:
                    # Log error but continue
                    print(f"Failed to create task: {task_result.get('error')}")

            # 5. Generate summary
            summary = self._generate_summary(project_details, filled_template, created_tasks)

            return {
                'success': True,
                'output': summary,
                'metrics': {
                    'total_tool_calls': len(created_tasks) + 1,  # +1 for get_project_details
                    'tasks_created': len(created_tasks),
                    'tasks_created_ids': [t['task_id'] for t in created_tasks if t.get('success')],
                    'tool_calls': ['get_project_details'] + ['create_task'] * len(created_tasks),
                },
                'input': f"Generate tasks for project {project_id}"
            }

        except Exception as e:
            import traceback
            return {
                'success': False,
                'error': str(e),
                'traceback': traceback.format_exc()
            }

    def _generate_summary(self, project_details: Dict, template: Dict, created_tasks: List[Dict]) -> str:
        """Generate human-readable summary of task generation."""
        project_name = project_details.get('name', 'Unknown Project')
        work_type = project_details.get('work_type', 'Unknown Type')
        complexity = project_details.get('complexity', 'medium')

        main_tasks = [t for t in created_tasks if 'parent_task' not in t]
        subtasks = [t for t in created_tasks if 'parent_task' in t]

        summary = f"""
**Task Generation Complete for: {project_name}**

**Project Details:**
- Type: {work_type}
- Complexity: {complexity}
- Template Used: {template['work_type']}

**Tasks Created:**
- Main Tasks: {len(main_tasks)}
- Subtasks: {len(subtasks)}
- Total: {len(created_tasks)}

**Main Task Breakdown:**
"""
        for i, task in enumerate(main_tasks, 1):
            task_name = task.get('name', 'Unnamed Task')
            depends_on = task.get('depends_on', {})
            if depends_on:
                summary += f"\n{i}. {task_name} (Depends on: {depends_on.get('task_name')})"
            else:
                summary += f"\n{i}. {task_name}"

        summary += f"""

**Status:**
All tasks created with status "awaiting_approval" for PM review.
Tasks with dependencies will be blocked until prerequisite tasks reach required status.

**Next Steps:**
1. Review generated tasks in project management system
2. Approve tasks that are ready to start
3. Assign tasks to appropriate team members
4. Monitor task dependencies and workflow
"""

        return summary.strip()

    def prepare_input(self, **kwargs) -> str:
        """
        Not used in template-based approach, but required by base class.
        """
        project_id = kwargs.get('project_id')
        return f"Generate tasks for project ID: {project_id}"


# Convenience function for easy usage
def generate_tasks_for_project(project_id: int, model_name: str = None) -> Dict[str, Any]:
    """
    Convenience function to generate tasks for a project using templates.

    This is the main entry point for task generation. It creates an agent
    and runs it on the specified project.

    Args:
        project_id: ID of the project to generate tasks for
        model_name: Optional OpenAI model name (default: gpt-4o-mini) - not used in template approach

    Returns:
        Dictionary with agent output and metrics:
        {
            'success': True/False,
            'output': 'Summary of generated tasks...',
            'metrics': {
                'tasks_created': 7,
                'tasks_created_ids': [1, 2, 3, 4, 5, 6, 7],
                ...
            }
        }

    Example:
        # Basic usage
        result = generate_tasks_for_project(project_id=123)
        if result['success']:
            print(f"Created {result['metrics']['tasks_created']} tasks")
            print(f"Task IDs: {result['metrics']['tasks_created_ids']}")
    """
    agent = ProjectTaskGeneratorAgent(model_name=model_name)
    return agent.run(project_id=project_id)
