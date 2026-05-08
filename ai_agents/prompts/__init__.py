from .slack_agent_prompt import SLACK_PROJECT_TASK_AGENT_PROMPT
from .gmail_agent_prompt import GMAIL_PROJECT_TASK_AGENT_PROMPT
from .task_revision_description_prompt import TASK_REVISION_DESCRIPTION_PROMPT
from .project_task_generator_prompt import PROJECT_TASK_GENERATOR_PROMPT
from .task_planner_prompt import TASK_PLANNER_PROMPT

__all__ = [
    'SLACK_PROJECT_TASK_AGENT_PROMPT',
    'GMAIL_PROJECT_TASK_AGENT_PROMPT',
    'PROJECT_TASK_GENERATOR_PROMPT',
    'TASK_REVISION_DESCRIPTION_PROMPT',
    'TASK_PLANNER_PROMPT',
]