"""
Deterministic handlers for the update_status workflow.

Routes to entity-specific status update tools (project, task, order, PO)
based on entity_type in collected_entities.
"""

import logging

logger = logging.getLogger(__name__)

_ENTITY_TYPE_LABELS = {
    "project": "Project",
    "task": "Task",
    "order": "Client Order (CO)",
    "purchase_order": "Purchase Order",
    "po": "Purchase Order",
}


def resolve_entity_for_status(workflow_state: dict) -> dict:
    """
    Look up the entity by type+id and surface current status.

    Sets draft_payload with current_status and valid_transitions so the
    LLM collect step can present the user with meaningful choices.
    """
    entities = workflow_state.get("collected_entities", {})
    entity_type = (entities.get("entity_type") or "").lower().replace(" ", "_")
    entity_id = entities.get("entity_id")

    if not entity_type or not entity_id:
        return {
            **workflow_state,
            "draft_payload": {
                **workflow_state.get("draft_payload", {}),
                "entity_resolved": False,
                "error": "Need both entity_type (project/task/order/purchase_order) and entity_id.",
            },
        }

    info: dict = {"entity_type": entity_type, "entity_id": entity_id}

    try:
        if entity_type == "project":
            from project.models import Project  # noqa

            obj = Project.objects.get(id=entity_id)
            info["current_status"] = obj.status
            info["entity_label"] = f"{obj.code} — {obj.name}"
        elif entity_type == "task":
            from project.models import Task  # noqa

            obj = Task.objects.get(id=entity_id)
            info["current_status"] = obj.status
            info["entity_label"] = f"Task #{entity_id}: {obj.name}"
        elif entity_type in ("order", "co"):
            from project.models import ClientOrder  # noqa

            obj = ClientOrder.objects.get(id=entity_id)
            info["current_status"] = obj.status
            info["entity_label"] = f"CO #{obj.code}"
        elif entity_type in ("purchase_order", "po"):
            from project.models import PurchaseOrder  # noqa

            obj = PurchaseOrder.objects.get(id=entity_id)
            info["current_status"] = obj.status
            info["entity_label"] = f"PO #{obj.code}"
        else:
            info["entity_resolved"] = False
            info["error"] = f"Unknown entity type '{entity_type}'. Use: project, task, order, purchase_order."
            return {**workflow_state, "draft_payload": {**workflow_state.get("draft_payload", {}), **info}}

        info["entity_resolved"] = True
    except Exception as exc:
        info["entity_resolved"] = False
        info["error"] = str(exc)

    return {
        **workflow_state,
        "draft_payload": {**workflow_state.get("draft_payload", {}), **info},
    }


def execute_update_status(workflow_state: dict) -> dict:
    """
    Delegate to the appropriate entity-specific status update tool.
    """
    entities = workflow_state.get("collected_entities", {})
    draft = workflow_state.get("draft_payload", {})

    entity_type = (entities.get("entity_type") or draft.get("entity_type") or "").lower().replace(" ", "_")
    entity_id = int(entities.get("entity_id") or draft.get("entity_id") or 0)
    new_status = entities.get("new_status", "")
    notes = entities.get("notes", "")

    if not entity_type or not entity_id or not new_status:
        return {
            **workflow_state,
            "execution_result": {"success": False, "error": "entity_type, entity_id, and new_status are required."},
        }

    result: dict = {}
    try:
        if entity_type == "project":
            from ai_agents.tools.project_tools import UpdateProjectStatusTool

            tool = UpdateProjectStatusTool()
            result = tool._run(project_id=entity_id, new_status=new_status, status_note=notes)
        elif entity_type == "task":
            from ai_agents.tools.task_tools import UpdateTaskStatusTool

            tool = UpdateTaskStatusTool()
            result = tool._run(task_id=entity_id, new_status=new_status, status_note=notes)
        elif entity_type in ("order", "co"):
            from ai_agents.tools.order_tools import UpdateOrderStatusTool

            tool = UpdateOrderStatusTool()
            result = tool._run(order_id=entity_id, status=new_status, note=notes)
        elif entity_type in ("purchase_order", "po"):
            from ai_agents.tools.purchase_order_tools import UpdatePurchaseOrderStatusTool

            tool = UpdatePurchaseOrderStatusTool()
            result = tool._run(po_id=entity_id, new_status=new_status)
        else:
            result = {"success": False, "error": f"Unknown entity type '{entity_type}'."}
    except Exception as exc:
        logger.exception("execute_update_status failed")
        result = {"success": False, "error": str(exc)}

    return {**workflow_state, "execution_result": result}
