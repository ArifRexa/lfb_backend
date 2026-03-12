"""
Workflow Registry — predefined workflow configs for guided workflows.

Each workflow config defines:
- Trigger phrases for intent matching
- Required/optional entities
- Steps (with types: deterministic, llm, hitl, conditional)
- Role-based access control
- Confirmation and write action requirements

Step types:
- "deterministic": plain Python function, no LLM call
- "llm": requires LLM to process (collect info, disambiguate, summarize)
- "hitl": requires human confirmation before proceeding
- "conditional": branching step based on workflow state
"""

from user.constants import UserRoleChoices

# Roles grouped for convenience
_ADMIN_ROLES = [
    UserRoleChoices.SUPER_ADMIN,
    UserRoleChoices.ADMIN,
    UserRoleChoices.OWNER,
]

_STAFF_ROLES = _ADMIN_ROLES + [
    UserRoleChoices.PROJECT_MANAGER,
]

_ALL_INTERNAL_ROLES = _STAFF_ROLES + [
    UserRoleChoices.DESIGN_LEAD,
    UserRoleChoices.PRODUCTION_LEAD,
]

WORKFLOW_REGISTRY = {
    "create_client": {
        "id": "create_client",
        "name": "Create Client",
        "type": "guided_write",
        "agent": "client_management",
        "triggers": [
            "create a new client",
            "add client",
            "set up a new account",
            "new customer",
            "add a company",
        ],
        "required_entities": ["client_name"],
        "optional_entities": [
            "parent_company",
            "contact_email",
            "phone",
            "status",
            "address",
        ],
        "steps": [
            {
                "name": "check_duplicate_clients",
                "type": "deterministic",
                "handler": "ai_agents.workflows.handlers.client_handlers.check_duplicate_clients",
            },
            {
                "name": "collect_missing_fields",
                "type": "llm",
                "description": "Ask user for required/optional fields not yet provided",
            },
            {
                "name": "build_client_preview",
                "type": "deterministic",
                "handler": "ai_agents.workflows.handlers.client_handlers.build_client_preview",
            },
            {
                "name": "confirm_creation",
                "type": "hitl",
                "description": "User confirms or edits the client record before saving",
            },
            {
                "name": "execute_create_client",
                "type": "deterministic",
                "handler": "ai_agents.workflows.handlers.client_handlers.execute_create_client",
            },
        ],
        "confirm_required": True,
        "allowed_roles": _STAFF_ROLES,
    },
    "create_task": {
        "id": "create_task",
        "name": "Create Task",
        "type": "guided_write",
        "agent": "task_management",
        "triggers": [
            "create a task",
            "add a task",
            "new task",
            "create task for",
        ],
        "required_entities": ["project_id", "task_name"],
        "optional_entities": [
            "description",
            "priority",
            "due_date",
            "assignee",
        ],
        "steps": [
            {
                "name": "resolve_project",
                "type": "conditional",
                "description": "Check if project_id is in focus context; if not, ask user",
            },
            {
                "name": "collect_task_details",
                "type": "llm",
                "description": "Gather task name, description, priority, due date",
            },
            {
                "name": "confirm_task",
                "type": "hitl",
                "description": "User confirms task details",
            },
            {
                "name": "execute_create_task",
                "type": "deterministic",
                "handler": "ai_agents.workflows.handlers.task_handlers.execute_create_task",
            },
        ],
        "confirm_required": True,
        "allowed_roles": _STAFF_ROLES,
    },
    "search_client": {
        "id": "search_client",
        "name": "Search Client",
        "type": "retrieval",
        "agent": "client_management",
        "triggers": [
            "find client",
            "search client",
            "look up client",
            "client info",
        ],
        "required_entities": ["query"],
        "optional_entities": [],
        "steps": [
            {
                "name": "execute_search",
                "type": "deterministic",
                "handler": "ai_agents.workflows.handlers.client_handlers.execute_search_clients",
            },
            {
                "name": "present_results",
                "type": "llm",
                "description": "Format and present search results to user",
            },
        ],
        "confirm_required": False,
        "allowed_roles": _ALL_INTERNAL_ROLES,
    },
}


def get_workflow_by_trigger(user_message: str) -> dict | None:
    """Match a user message to a workflow config by trigger phrases."""
    message_lower = user_message.lower().strip()
    for workflow_id, config in WORKFLOW_REGISTRY.items():
        for trigger in config["triggers"]:
            if trigger in message_lower:
                return config
    return None
