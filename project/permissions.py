from typing import Literal
from project.constants import TaskStatusChoices
from project.models import Task
from user.constants import UserRoleChoices


def has_task_status_change_permission(
    task: Task,
    status: TaskStatusChoices,
    role: UserRoleChoices | Literal["default"] = "default",
):
    task_scope = ""
    if not task.parent:
        task_scope = "task"
    elif task.parent:
        task_scope = "subtask"
    elif task.parent_version:
        task_scope = "revision"
    role_status_mapping = TaskStatusChoices.get_role_status_mapping()
    mapped_item = role_status_mapping.get(role, role_status_mapping.get("default"))
    if status in mapped_item[task_scope]:
        return True
    return False
