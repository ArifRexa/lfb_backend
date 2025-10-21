"""
Project Task Generator Agent - Analyzes project requirements and generates actionable tasks.

This agent acts as a Product Manager who:
- Analyzes comprehensive project information
- Applies domain expertise based on project type
- Breaks down projects into logical, actionable tasks
- Creates tasks with appropriate priority and structure
"""
from typing import Any, Dict, List

from langchain_core.tools import BaseTool

from ai_agents.agents.base import BaseAgent
from ai_agents.tools import (
    GetProjectDetailsTool,
    GetProjectTasksTool,
    CreateTaskTool,
)
from ai_agents.prompts import PROJECT_TASK_GENERATOR_PROMPT


class ProjectTaskGeneratorAgent(BaseAgent):
    """
    Agent that analyzes project requirements and generates tasks.

    This agent receives a project_id and:
    1. Fetches comprehensive project details
    2. Analyzes the project type, complexity, and requirements
    3. Creates appropriate tasks based on domain expertise
    4. Returns the created tasks

    Usage:
        agent = ProjectTaskGeneratorAgent()
        result = agent.run(project_id=123)

        # With custom model settings
        agent = ProjectTaskGeneratorAgent(
            model_name="gpt-4o",
            temperature=0.2
        )
        result = agent.run(project_id=123)
    """

    agent_name = "project_task_generator_agent"
    default_model = "gpt-4o-mini"  # Using cost-effective model
    default_temperature = 0.2  # Slightly higher for creative task generation
    default_max_tokens = 8000  # More tokens for comprehensive task generation

    def get_system_prompt(self) -> str:
        """Return the system prompt for this agent."""
        return PROJECT_TASK_GENERATOR_PROMPT

    def get_tools(self) -> List[BaseTool]:
        """Return list of tools available to this agent."""
        return [
            # Project tools
            GetProjectDetailsTool(),
            GetProjectTasksTool(),
            # Task creation tools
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

    def prepare_input(self, **kwargs) -> str:
        """Transform input into a prompt for the agent."""
        project_id = kwargs.get('project_id')

        prompt = f"""
**PROJECT ANALYSIS & TASK GENERATION REQUEST**

You have been assigned to analyze and create tasks for Project ID: {project_id}

**YOUR MISSION:**
Act as an experienced Product Manager and break down this project into actionable tasks that a team can execute.

**STEP-BY-STEP INSTRUCTIONS:**

1. **GET PROJECT INFORMATION:**
   - Call get_project_details(project_id={project_id}) FIRST
   - This will give you all the information you need about the project

2. **ANALYZE THE PROJECT:**
   - What type of project is this? (Look at work_type field)
   - What is the complexity level? (simple, medium, complex)
   - What is the priority and deadline?
   - Read the description and brief carefully - these contain the requirements
   - Check additional_details for domain-specific requirements

3. **CHECK EXISTING TASKS:**
   - Call get_project_tasks(project_id={project_id}) to see if tasks already exist
   - Avoid creating duplicate tasks
   - If tasks exist, analyze if more are needed or if they're sufficient

4. **CREATE TASKS:**
   - Based on your analysis, create appropriate tasks
   - Use create_task() for EACH task you want to add
   - Include clear names and detailed descriptions
   - Set appropriate priorities (1-5)
   - Consider creating subtasks for complex tasks

5. **PROVIDE SUMMARY:**
   - Explain your task breakdown strategy
   - List all tasks you created
   - Mention any assumptions or recommendations

**REMEMBER:**
- ALWAYS call get_project_details() FIRST before creating tasks
- ALWAYS check existing tasks to avoid duplicates
- ACTUALLY CREATE tasks using create_task() - don't just describe them
- Think like a PM who needs to enable the team to execute

Begin your analysis now!
"""

        return prompt.strip()


# Convenience function for easy usage
def generate_tasks_for_project(project_id: int, model_name: str = None) -> Dict[str, Any]:
    """
    Convenience function to generate tasks for a project.

    This is the main entry point for task generation. It creates an agent
    and runs it on the specified project.

    Args:
        project_id: ID of the project to generate tasks for
        model_name: Optional OpenAI model name (default: gpt-4o-mini)

    Returns:
        Dictionary with agent output and metrics:
        {
            'success': True/False,
            'output': 'Agent summary...',
            'metrics': {
                'tasks_created': 5,
                'tasks_created_ids': [1, 2, 3, 4, 5],
                'tool_calls': ['get_project_details', 'create_task', ...],
                ...
            },
            'input': 'The prompt sent to agent...'
        }

    Example:
        # Basic usage
        result = generate_tasks_for_project(project_id=123)
        if result['success']:
            print(f"Created {result['metrics']['tasks_created']} tasks")
            print(f"Task IDs: {result['metrics']['tasks_created_ids']}")

        # With custom model
        result = generate_tasks_for_project(
            project_id=123,
            model_name="gpt-4o"  # Use more powerful model
        )
    """
    agent = ProjectTaskGeneratorAgent(model_name=model_name)
    return agent.run(project_id=project_id)
