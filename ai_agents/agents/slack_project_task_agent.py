"""
Slack Project Task Agent - Analyzes Slack messages and manages tasks for projects.

This agent receives:
- New Slack messages for a specific project
- Existing tasks for that project
- Analyzes conversations for action items
- Creates new tasks or updates existing tasks
"""
from typing import Any, Dict, List
from datetime import datetime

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
        """Transform input into a prompt for the agent with full project context."""
        project_id = kwargs.get('project_id')
        project_name = kwargs.get('project_name', f'Project #{project_id}')
        messages = kwargs.get('messages', [])
        existing_tasks = kwargs.get('existing_tasks', [])
        slack_channel_name = kwargs.get('slack_channel_name', 'unknown')

        project_tool = GetProjectDetailsTool()
        project_details = project_tool._run(project_id)

        deadline_str = project_details.get('desired_due_date')
        urgency_note = ""
        days_remaining = None
        if deadline_str:
            try:
                deadline = datetime.fromisoformat(deadline_str)
                days_remaining = (deadline - datetime.now()).days
                if days_remaining < 0:
                    urgency_note = f"🚨 OVERDUE by {abs(days_remaining)} days!"
                elif days_remaining < 3:
                    urgency_note = f"🚨 CRITICAL: Only {days_remaining} days remaining!"
                elif days_remaining < 7:
                    urgency_note = f"⚠️ URGENT: Only {days_remaining} days remaining!"
                elif days_remaining < 14:
                    urgency_note = f"⏰ {days_remaining} days until deadline"
                else:
                    urgency_note = f"{days_remaining} days until deadline"
            except:
                urgency_note = "Deadline: " + deadline_str

        # Calculate revision budget (NEW!)
        revisions_allowed = project_details.get('num_allowed_task_revisions', 0)
        revisions_used = project_details.get('count_used_task_revisions', 0)
        revisions_remaining = revisions_allowed - revisions_used

        # Domain-specific context (NEW!)
        work_type = project_details.get('work_type', 'Unknown')
        work_type_category = project_details.get('work_type_category', 'unknown')
        complexity = project_details.get('complexity', 'medium')

        domain_notes = ""
        if work_type_category == 'merchandise':
            quantity = project_details.get('quantity', 'N/A')
            merch_item = project_details.get('merch_item', 'item')
            decoration = project_details.get('decoration_method', 'N/A')
            sizes_list = project_details.get('sizes', [])
            sizes_text = ', '.join([f"{s['size_option_label']} {s['size_option_cut']}: {s['quantity']}" for s in sizes_list]) if sizes_list else 'N/A'

            domain_notes = f"""
**MERCHANDISE PROJECT SPECIFICS:**
- Item: {merch_item}
- Quantity: {quantity}
- Sizes: {sizes_text}
- Decoration: {decoration}
- Shipping to: {project_details.get('ship_to_name', 'N/A')}

**What to watch for in messages:**
- Quantity changes (affects production timeline)
- Size distribution updates
- Design/decoration changes (may need sample re-approval)
- Shipping address updates
- Delivery timeline discussions
"""

        # Separate main tasks and subtasks (NEW!)
        main_tasks = [t for t in existing_tasks if not t.get('parent_task')]
        subtasks = [t for t in existing_tasks if t.get('parent_task')]

        # Format messages for display
        messages_text = self._format_messages(messages)

        # Format tasks for display with better organization
        main_tasks_text = self._format_tasks(main_tasks) if main_tasks else "(No main tasks yet)"
        subtasks_text = self._format_tasks(subtasks) if subtasks else "(No subtasks yet)"

        prompt = f"""
You are analyzing Slack messages for project: **{project_name}** (ID: {project_id})
Slack channel: #{slack_channel_name}

**📊 PROJECT CONTEXT:**
- Type: {work_type} ({complexity} complexity)
- Category: {work_type_category}
- Status: {project_details.get('status', 'unknown')}
- Priority: {project_details.get('priority', 'N/A')}
- Client: {project_details.get('client', {}).get('name', 'N/A')}

**⏰ TIMELINE:**
- Deadline: {deadline_str or 'Not set'}
- {urgency_note}

{domain_notes}

**📨 NEW SLACK MESSAGES ({len(messages)} total):**
{messages_text}

**📋 EXISTING TASKS:**

Main Tasks ({len(main_tasks)}):
{main_tasks_text}

Subtasks ({len(subtasks)}):
{subtasks_text}

**YOUR TASK:**
Analyze the Slack messages IN THE CONTEXT of this {work_type} project and determine what tasks need to be created or updated.

**CRITICAL ANALYSIS FRAMEWORK:**

1. **Understand Project Phase:**
   - Is this project in planning, design, production, review, or delivery phase?
   - What phase do the messages relate to?

2. **Identify Action Items:**
   - New work requests → Create NEW task (main or subtask)
   - Changes to existing work → UPDATE existing task (use AI suggestions)
   - General discussion → No action needed

3. **Decision Tree:**
   FOR EACH actionable message:

   a) Is this a NEW requirement not covered by existing tasks?
      → Create NEW main task OR subtask (under appropriate main task)

   b) Is this a change/update to an EXISTING task?
      → Call update_task() with AI suggestions (status → awaiting_approval)
      → Include revision budget warning if low

   c) Is this a revision request for COMPLETED work?
      → Only suggest if revisions_remaining > 0
      → Warn PM about revision budget

   d) Is this just discussion/questions?
      → No task action needed, maybe send Slack reply

4. **Main Task vs. Subtask Decision:**
   - Is this a major deliverable? → Main task
   - Is this a smaller piece of existing main task? → Subtask
   - Check if a related main task exists before creating subtask

5. **Task Dependencies - HOW TO IDENTIFY AND CREATE:**

   **What you see in task list:**
   - Tasks with ⛓️ symbol have dependencies
   - Format: "⛓️ Depends on: [ID: X] Task Name (must reach 'completed' status, currently: pending)"
   - This means: Current task is BLOCKED until task X reaches the required status

   **When to create a dependency:**
   Look for these phrases in messages:
   - "once we get/have [X]..." → New task depends on X
   - "after [X] is done..." → New task depends on X
   - "when we receive [X]..." → New task depends on X
   - "can't start until [X]..." → New task depends on X
   - "need [X] before..." → New task depends on X

   **HOW TO CREATE (concrete example):**
   Message: "Once we get the logo from client, create 3 mockup designs"

   Step 1: Find existing task about "logo" or "gather logo" or "brand assets"
   → Found: [ID: 31] "Gather Company Logo and Brand Information"

   Step 2: Create new task with dependency:
   ```
   create_task(
       project_id=1,
       name="Create 3 Mug Mockup Designs",
       description="<p>Create 3 different design concepts...</p>",
       depends_on_task_id=31,  ← ID of the blocking task
       dependent_status="completed",  ← Status it must reach
       priority=2,
       status="awaiting_approval"
   )
   ```

   **Common dependency patterns:**
   - Design approval → Production (can't produce without approved design)
   - Sample approval → Bulk order (can't order bulk without approved sample)
   - Content gathering → Design work (need content before designing)
   - Review → Delivery (can't deliver without review)

6. **Priority Assignment:**
   Based on deadline urgency:
   - {days_remaining or 'N/A'} days remaining
   {"- Set priority 1-2 for ALL new tasks (URGENT deadline!)" if days_remaining and days_remaining < 7 else ""}
   {"- Set priority 2-3 for time-sensitive tasks" if days_remaining and days_remaining < 14 else ""}
   {"- Set priority 3-4 for normal tasks" if not days_remaining or days_remaining >= 14 else ""}

**IMPORTANT GUIDELINES:**

✅ **DO:**
- Check existing tasks thoroughly before creating duplicates
- Create subtasks under relevant main tasks when possible
- Include Slack message context in descriptions ("Client mentioned in Slack...")
- **Format all task descriptions as HTML inside <p> tags (e.g., <p>Description here</p>). Use <br> for line breaks, <strong> for bold, <em> for emphasis, <ul>/<li> for lists.**
- Set status to "awaiting_approval" for PM review
- Consider deadline urgency when setting priority
- Be specific about WHO said WHAT in the task description

❌ **DON'T:**
- Create tasks for general discussions
- Duplicate existing tasks
- Ignore revision budget constraints
- Update tasks frivolously (each update consumes revision budget awareness)
- Create main tasks when a subtask would suffice

**DOMAIN-SPECIFIC TIPS ({work_type_category}):**
{"- Watch for: quantity changes, size updates, decoration changes, shipping updates" if work_type_category == 'merchandise' else ""}
{"- Watch for: design feedback, revision requests, client approvals" if work_type_category == 'design' else ""}
{"- Watch for: feature requests, bug reports, technical changes" if work_type_category == 'digital' else ""}

**OUTPUT FORMAT:**
Provide a clear summary of:

1. **Messages Analysis:**
   - What action items you found
   - What are just discussions

2. **Tasks Created:**
   - List each task created with ID and name
   - Specify if main task or subtask (and parent)
   - Explain reasoning

3. **Tasks Updated:**
   - List each task updated with ID
   - What changed and why
   - Note revision budget impact

4. **Decisions Made:**
   - What you decided to skip and why
   - Any warnings about deadline or revision budget

**🚨 REMINDER BEFORE YOU RESPOND:**
- Have you called create_task for EVERY new task you identified?
- Have you called update_task for EVERY task modification you identified?
- Your summary should only include tasks where you ACTUALLY called the tool
- If you haven't called tools yet, CALL THEM NOW before providing your summary!

Be thorough, context-aware, and actionable!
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

            # Build task line
            task_line = f"- [ID: {task_id}] {name} (Status: {status}, Priority: {priority}){ai_badge}"

            # Add dependency information if present
            depends_on_task = task.get('depends_on_task')
            if depends_on_task:
                dependent_status = task.get('dependent_status', 'completed')
                task_line += f"\n  ⛓️ Depends on: [ID: {depends_on_task['id']}] {depends_on_task['name']} (must reach '{dependent_status}' status, currently: {depends_on_task['status']})"

            # Add parent task information if present (subtask)
            parent_task = task.get('parent_task')
            if parent_task:
                task_line += f"\n  ↳ Subtask of: [ID: {parent_task['id']}] {parent_task['name']}"

            formatted.append(task_line)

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
