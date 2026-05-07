"""
Deterministic handlers for the create_shipment workflow.
Plain Python — no LLM calls, no async.
"""

import logging

logger = logging.getLogger(__name__)


def resolve_shipment_context(workflow_state: dict) -> dict:
    """
    Deterministic step 1 — resolve task/order → CO items + addresses.

    Reads:  workflow_state["collected_entities"] for task_id or order_id
    Writes: workflow_state["draft_payload"]["context"]
    """
    from ai_agents.tools.shipment_tools import ResolveShipmentContextTool

    entities = workflow_state.get("collected_entities", {})
    task_id = entities.get("task_id")
    order_id = entities.get("order_id")

    tool = ResolveShipmentContextTool()
    context = tool._run(task_id=task_id, order_id=order_id)

    if "error" in context:
        return {
            **workflow_state,
            "error": context["error"],
        }

    return {
        **workflow_state,
        "draft_payload": {
            **workflow_state.get("draft_payload", {}),
            "context": context,
        },
    }


def execute_create_shipment(workflow_state: dict) -> dict:
    """
    Deterministic step 4 — write Shipment + ShipmentItems to DB.

    Reads: workflow_state["draft_payload"]["confirmed"]
    Writes: workflow_state["draft_payload"]["result"]
    """
    from ai_agents.tools.shipment_tools import CreateShipmentTool

    confirmed = workflow_state.get("draft_payload", {}).get("confirmed", {})
    if not confirmed:
        # Fallback: try reading directly from draft_payload (some consumers write here)
        confirmed = workflow_state.get("draft_payload", {})

    required = ["order_id", "client_id", "ship_to_address_id", "ship_from_address_id",
                "return_to_address_id", "items"]
    for field in required:
        if not confirmed.get(field) and confirmed.get(field) != 0:
            return {
                **workflow_state,
                "error": f"Missing required field for shipment creation: {field}",
            }

    tool = CreateShipmentTool()
    result = tool._run(
        order_id=confirmed["order_id"],
        client_id=confirmed["client_id"],
        ship_to_address_id=confirmed["ship_to_address_id"],
        ship_from_address_id=confirmed["ship_from_address_id"],
        return_to_address_id=confirmed["return_to_address_id"],
        items=confirmed["items"],
        tracking_number=confirmed.get("tracking_number"),
        ship_via=confirmed.get("ship_via", ""),
    )

    return {
        **workflow_state,
        "draft_payload": {
            **workflow_state.get("draft_payload", {}),
            "result": result,
        },
    }
