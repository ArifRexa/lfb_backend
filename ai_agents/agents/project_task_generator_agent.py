"""
Project Task Generator Agent - AI-powered project manager for task breakdown.

This agent acts as an experienced PM, analyzing projects and creating detailed task breakdowns:

**Key Features:**
1. **Complexity Assessment:** Evaluates project as Simple/Medium/Complex
2. **Subtask Decision Tree:** Applies 4-question framework to determine when to break tasks down
3. **Dependency Management:** Identifies hard blockers vs parallel work
4. **Template-Guided:** Uses domain templates as reference, not rigid rules
5. **Role-Aware:** Includes department/specialist hints in task descriptions

**Workflow:**
1. Agent fetches project details and selects appropriate template
2. LLM receives project info + template reference + PM frameworks
3. LLM analyzes complexity and applies decision tree to each task
4. LLM creates tasks/subtasks with proper dependencies via CreateTaskTool
5. Returns comprehensive task breakdown ready for team execution

**Benefits:**
- Creates subtasks for complex work (not just main tasks)
- Sets up proper task dependencies (only hard blockers)
- Adapts to project complexity (doesn't over/under-engineer)
- Provides role hints for team assignment
"""
from typing import Any, Dict, List
from datetime import date, datetime, timedelta

from langchain_core.tools import BaseTool

from ai_agents.agents.base import BaseAgent
from ai_agents.tools import (
    GetProjectDetailsTool,
    CreateTaskTool,
    UpdateTaskTool,
)
from ai_agents.task_templates import get_template_for_project, fill_template_with_project_data
from ai_agents.prompts import PROJECT_TASK_GENERATOR_PROMPT


class ProjectTaskGeneratorAgent(BaseAgent):
    """
    AI Project Manager agent for intelligent task breakdown.

    Uses PM frameworks to:
    - Assess project complexity (Simple/Medium/Complex)
    - Apply subtask decision tree (4-question framework)
    - Identify hard blocker dependencies vs parallel work
    - Create tasks with role hints for team assignment
    - Generate subtasks for complex work

    Usage:
        agent = ProjectTaskGeneratorAgent()
        result = agent.run(project_id=123)
    """

    agent_name = "project_task_generator_agent"
    default_model = "gpt-4o-mini"
    default_temperature = 0.1  # Low temperature for consistent, predictable task generation
    default_max_tokens = 8000
    # Each create_task is ~2 graph steps (tool call + tool result). The prompt
    # tells the LLM to make subtasks for every main task, so 8 main × 4 sub
    # = 64+ steps for a complex project. Default 50 is too tight — observed
    # crash on Flavius Portfolio after ~17 tasks. Raised to 150 to give the
    # batch path enough headroom; bound is the prompt's task cap, not this.
    default_recursion_limit = 150

    def get_system_prompt(self) -> str:
        """Return system prompt for task generation."""
        return PROJECT_TASK_GENERATOR_PROMPT

    def get_tools(self) -> List[BaseTool]:
        """
        Return list of tools available to LLM.

        Note: LLM only needs task creation/update tools.
        The agent handles fetching project details and template preparation.
        """
        return [
            CreateTaskTool(),
            UpdateTaskTool(),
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
        Generate tasks for a project using PM frameworks.

        Process:
        1. Fetches project details and selects domain template
        2. Prepares prompt with project info + template reference + PM frameworks
        3. LLM applies complexity assessment and decision trees
        4. LLM creates tasks/subtasks with dependencies via tools

        Args:
            project_id: ID of the project

        Returns:
            Dictionary with success status, LLM output, and metrics
        """
        project_id = kwargs.get('project_id')

        try:
            # Step 1: Agent fetches project details (not LLM)
            project_tool = GetProjectDetailsTool()
            project_details = project_tool._run(project_id)

            if 'error' in project_details:
                return {
                    'success': False,
                    'error': project_details['error']
                }

            # Step 2: Agent gets template and fills it with project data
            template = get_template_for_project(project_details)
            filled_template = fill_template_with_project_data(template, project_details)

            # Step 3: Add this data to kwargs for prepare_input to use
            kwargs['project_details'] = project_details
            kwargs['filled_template'] = filled_template

            # Step 4: Call base agent run() which will invoke LLM
            return super().run(**kwargs)

        except Exception as e:
            import traceback
            return {
                'success': False,
                'error': str(e),
                'traceback': traceback.format_exc()
            }

    def prepare_input(self, **kwargs) -> str:
        """
        Prepare comprehensive prompt with project info and filled template reference.
        """
        project_id = kwargs.get('project_id')
        project_details = kwargs.get('project_details', {})
        filled_template = kwargs.get('filled_template', {})

        # Compact project information with None-safe handling
        work_type = project_details.get('work_type') or 'Not specified'
        work_type_category = project_details.get('work_type_category') or ''
        work_type_category_display = f"({work_type_category.lower()})" if work_type_category else ''

        complexity = project_details.get('complexity') or 'Not set'
        priority = project_details.get('priority', 3)

        client_info = project_details.get('client') or {}
        client_name = client_info.get('name', 'N/A') if isinstance(client_info, dict) else 'N/A'
        client_email = client_info.get('email', 'N/A') if isinstance(client_info, dict) else 'N/A'

        description = project_details.get('description') or 'No description provided'
        brief = project_details.get('brief') or 'No brief provided'

        # Calculate timeline information for due date planning
        today = date.today()
        today_str = today.strftime('%Y-%m-%d')

        # Get project deadline (prefer desired_due_date, fallback to est_end_date)
        desired_due = project_details.get('desired_due_date')
        est_end = project_details.get('est_end_date')
        deadline = desired_due or est_end

        # Calculate available days and deadline info
        available_days = None
        deadline_info = "Not set"
        timeline_warning = ""

        if deadline:
            try:
                # Parse deadline (could be string or date object)
                if isinstance(deadline, str):
                    deadline_date = datetime.strptime(deadline, '%Y-%m-%d').date()
                else:
                    deadline_date = deadline

                available_days = (deadline_date - today).days
                deadline_info = f"{deadline} ({available_days} days from today)"

                # Add warnings for tight timelines
                if available_days < 0:
                    timeline_warning = "⚠️ **WARNING:** Deadline has PASSED! Prioritize and compress timeline."
                elif available_days < 7:
                    timeline_warning = "⚠️ **WARNING:** Very tight timeline! Minimize tasks and compress durations."
                elif available_days < 14:
                    timeline_warning = "📋 **NOTE:** Moderate timeline - keep tasks focused and efficient."
            except (ValueError, TypeError):
                deadline_info = f"{deadline} (unable to calculate days)"
        else:
            # No deadline set - provide default guidance
            timeline_warning = "📋 **NOTE:** No deadline set. Assume 2-3 weeks based on complexity."
            if complexity and complexity.lower() == 'simple':
                available_days = 14  # 2 weeks for simple
            elif complexity and complexity.lower() == 'complex':
                available_days = 28  # 4 weeks for complex
            else:
                available_days = 21  # 3 weeks default

        project_info = f"""
## PROJECT DETAILS

**ID:** {project_details.get('id')} | **Name:** {project_details.get('name', 'Unnamed Project')}
**Work Type:** {work_type} {work_type_category_display}
**Complexity:** {complexity} | **Priority:** {priority}

**Client:** {client_name} ({client_email})

**Description:**
{description}

**Brief:**
{brief}

**Timeline & Due Dates:**
- **TODAY:** {today_str} ← Use this as starting point for due dates!
- **Project Deadline:** {deadline_info}
- **Available Days:** {available_days if available_days else 'Calculate based on complexity'}
- Desired Due: {project_details.get('desired_due_date') or 'Not set'}
- Est End: {project_details.get('est_end_date') or 'Not set'}
{timeline_warning}
"""

        # Add merchandise-specific info if applicable (None-safe)
        if work_type_category and work_type_category.upper() == 'MERCHANDISE':
            # Handle multiple merch items
            merch_items = project_details.get('merch_items', [])
            merch_items_str = ""
            if merch_items:
                for idx, item in enumerate(merch_items, 1):
                    sizes_info = item.get('sizes') or 'N/A'
                    merch_items_str += f"\n  {idx}. {item.get('merch_item_name') or 'N/A'}"
                    if item.get('brand'):
                        merch_items_str += f" - Brand: {item.get('brand')}"
                    if item.get('decoration_method'):
                        merch_items_str += f", Decoration: {item.get('decoration_method')}"
                    if sizes_info and sizes_info != 'N/A':
                        merch_items_str += f", Sizes: {sizes_info}"
            else:
                merch_items_str = "\n  None specified"

            shipping_address = (project_details.get('ship_to_address') or '').strip()
            if project_details.get('ship_to_city'):
                shipping_address += f", {project_details.get('ship_to_city')}"
            if project_details.get('ship_to_state'):
                shipping_address += f", {project_details.get('ship_to_state')}"
            if project_details.get('ship_to_zip'):
                shipping_address += f" {project_details.get('ship_to_zip')}"

            project_info += f"""
**Merchandise:**{merch_items_str}
- Delivery: {project_details.get('delivery_method') or 'N/A'}
- Ship To: {project_details.get('ship_to_name') or 'N/A'} at {shipping_address if shipping_address else 'N/A'}
"""

        # Compact template reference
        template_ref = f"""
## TEMPLATE REFERENCE ({filled_template.get('work_type')})

Below is a suggested structure for {filled_template.get('work_type')} projects.
Use as inspiration, but adapt to THIS project's actual needs!

"""
        # Add merchandise-specific note about sample tasks
        work_type_category = project_details.get('work_type_category', '').lower()
        if work_type_category == 'merchandise':
            # Check if client mentioned samples in description or brief
            description = (project_details.get('description') or '').lower()
            brief = (project_details.get('brief') or '').lower()
            combined_text = description + ' ' + brief
            sample_keywords = ['sample', 'proof', 'test print', 'prototype']
            client_wants_sample = any(keyword in combined_text for keyword in sample_keywords)

            if client_wants_sample:
                template_ref += """⚠️ **NOTE:** Client REQUESTED samples in their description. Include "Order Production Sample" and "Client Sample Approval" tasks.

"""
            else:
                template_ref += """🚨 **IMPORTANT:** Client did NOT request samples. SKIP "Order Production Sample" and "Client Sample Approval" tasks!
Go directly from "Client Design Approval" → "Production - Full Run" → "Shipping & Delivery"

"""

        for idx, main_task in enumerate(filled_template.get('main_tasks', []), 1):
            deps = f"→ depends on #{main_task.get('depends_on_order')}" if main_task.get('depends_on_order') else ""
            subtask_count = len(main_task.get('subtasks', []))
            subtasks_note = f" [{subtask_count} subtasks]" if subtask_count > 0 else ""

            template_ref += f"{idx}. {main_task.get('name')}{subtasks_note} {deps}\n"

            # Show subtask names only
            if main_task.get('subtasks'):
                for subtask in main_task.get('subtasks', []):
                    template_ref += f"   - {subtask.get('name')}\n"

        # Final instructions
        instructions = f"""

## YOUR TASK: Create Tasks for Project #{project_id}

Follow the framework from your system prompt:
1. **ASSESS:** Review complexity ({project_details.get('complexity')})
2. **APPLY DECISION TREE:** For each main task, determine if subtasks needed
3. **IDENTIFY DEPENDENCIES:** Only use depends_on_task_id for HARD BLOCKERS
4. **CALCULATE DUE DATES:** Based on TODAY ({today_str}) and available time ({available_days} days)
5. **CREATE TASKS:** Call create_task() for each task/subtask with due_at

**Key Points:**
- Use template above as reference, NOT rigid copy
- Adapt to THIS project's specific needs
- **Use `role` parameter for auto-assignment** (e.g., role="Designer", role="Project Manager")
- **ALWAYS set `due_at` for EVERY task** (see DUE DATE CALCULATION in system prompt)
- Keep descriptions RICH and contextual - reference project name and details!
- Use HTML formatting for descriptions with `<strong>` for emphasis
- status="awaiting_approval" for all tasks
- Save returned task_id for creating subtasks/dependencies

**Due Date Calculation for this project:**
- Start from: {today_str}
- Deadline: {deadline_info}
- Distribute {available_days} days across all task phases
- Format: "YYYY-MM-DD HH:MM:SS" (e.g., "2025-01-20 17:00:00")

**Role Auto-Assignment:**
Available roles: "Designer", "Project Manager", "Production Lead", "Junior Designer", "Photographer"

**Example with due_at:**
```python
create_task(
    project_id={project_id},
    name="Create Design Mockups",
    description="<p>For the <strong>Project Name</strong>, create 3 mockup concepts...</p>",
    role="Designer",
    priority=1,
    due_at="2025-01-20 17:00:00",  # ← ALWAYS include due_at!
    status="awaiting_approval"
)
```

**Remember:**
- Apply SUBTASK DECISION TREE and DEPENDENCY LOGIC from your training!
- Write DETAILED descriptions referencing project name and specifics!
- Set REALISTIC due dates based on task complexity and dependencies!

Begin creating tasks NOW using create_task() tool!
"""

        return project_info + template_ref + instructions


# Convenience function for easy usage
def generate_tasks_for_project(project_id: int, model_name: str = None) -> Dict[str, Any]:
    """
    Generate tasks for a project using AI Project Manager agent.

    The agent applies PM frameworks:
    1. Complexity assessment (Simple/Medium/Complex)
    2. Subtask decision tree (4-question framework)
    3. Dependency identification (hard blockers only)
    4. Role-aware task creation

    Args:
        project_id: ID of the project to generate tasks for
        model_name: Optional OpenAI model name (default: gpt-4o-mini)

    Returns:
        Dictionary with agent output and metrics:
        {
            'success': True/False,
            'output': 'LLM summary of task creation...',
            'metrics': {
                'total_tool_calls': X,
                'tool_calls': ['create_task', ...],
            }
        }

    Example:
        result = generate_tasks_for_project(project_id=123)
        if result['success']:
            print(result['output'])
            print(f"Created {result['metrics']['total_tool_calls']} tasks")
    """
    agent = ProjectTaskGeneratorAgent(model_name=model_name)
    return agent.run(project_id=project_id)
