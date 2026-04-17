"""
Deterministic handlers for the create_task workflow.

These are plain Python functions — no LLM calls, no async.
Each receives workflow_state dict and returns updated workflow_state dict.
"""

import logging

logger = logging.getLogger(__name__)


def execute_create_task(workflow_state: dict) -> dict:
    """
    Create a task using the existing CreateTaskTool.

    No LLM — direct tool call.
    """
    from ai_agents.tools.task_tools import CreateTaskTool

    tool = CreateTaskTool()
    entities = workflow_state.get("collected_entities", {})

    project_id = entities.get("project_id")
    task_name = entities.get("task_name", "")

    if not project_id:
        return {
            **workflow_state,
            "error": "Project ID is required to create a task",
        }

    if not task_name:
        return {
            **workflow_state,
            "error": "Task name is required",
        }

    result = tool._run(
        project_id=int(project_id),
        name=task_name,
        description=entities.get("description", ""),
        priority=int(entities.get("priority", 3)),
        due_at=entities.get("due_date"),
    )

    return {
        **workflow_state,
        "draft_payload": {
            **workflow_state.get("draft_payload", {}),
            "result": result,
        },
    }
