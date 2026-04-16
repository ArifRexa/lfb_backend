"""
Deterministic handlers for purchase order workflows.

Plain Python functions — no LLM calls, no async.
Each receives workflow_state dict and returns updated workflow_state dict.
"""

import logging
from django.conf import settings

logger = logging.getLogger(__name__)

# Account number messages appended when FedEx or UPS is selected as ship_via.
# Accounts are stored in Django settings (FEDEX_ACCOUNT_NUMBER / UPS_ACCOUNT_NUMBER).
_SHIP_VIA_ACCOUNT_MESSAGES = {
    "fedex": "PO number must be referenced when using FedEx account number: {account}.",
    "ups":   "PO number must be referenced when using UPS account number: {account}.",
}

_SHIP_VIA_SETTING_KEYS = {
    "fedex": "FEDEX_ACCOUNT_NUMBER",
    "ups":   "UPS_ACCOUNT_NUMBER",
}


def _append_ship_via_message(notes: str, ship_via: str) -> str:
    """
    If ship_via is FedEx or UPS, append the account-number reference message.
    Safe to call even if setting is not configured (skips silently).
    """
    key = (ship_via or "").lower().strip()
    template = _SHIP_VIA_ACCOUNT_MESSAGES.get(key)
    if not template:
        return notes

    setting_key = _SHIP_VIA_SETTING_KEYS[key]
    account = getattr(settings, setting_key, "")
    if not account:
        logger.warning("Ship-via '%s' selected but %s is not configured in settings.", ship_via, setting_key)
        return notes

    message = template.format(account=account)
    if message in (notes or ""):
        return notes  # already present, don't duplicate

    return f"{notes}\n\n{message}".strip() if notes else message


def resolve_vendor(workflow_state: dict) -> dict:
    """
    Look up vendor by ID or name from collected entities.
    No LLM — direct DB lookup.
    """
    from purchase_order.models.vendor import Vendor

    entities = workflow_state.get("collected_entities", {})
    vendor_id = entities.get("vendor_id")
    vendor_name = entities.get("vendor_name")

    if vendor_id:
        vendor = Vendor.objects.filter(id=vendor_id).first()
        if vendor:
            return {
                **workflow_state,
                "collected_entities": {
                    **entities,
                    "vendor_id": vendor.id,
                    "vendor_resolved_name": vendor.name,
                },
            }
        return {**workflow_state, "error": f"Vendor with ID {vendor_id} not found"}

    if vendor_name:
        matches = list(
            Vendor.objects.filter(name__icontains=vendor_name).values("id", "name")[:5]
        )
        if len(matches) == 1:
            return {
                **workflow_state,
                "collected_entities": {
                    **entities,
                    "vendor_id": matches[0]["id"],
                    "vendor_resolved_name": matches[0]["name"],
                },
            }
        elif len(matches) > 1:
            return {
                **workflow_state,
                "draft_payload": {
                    **workflow_state.get("draft_payload", {}),
                    "vendor_candidates": matches,
                },
                "needs_disambiguation": True,
            }

    return {**workflow_state, "needs_input": ["vendor_id or vendor_name"]}


def build_po_preview(workflow_state: dict) -> dict:
    """
    Format a preview card for the purchase order from collected entities.
    No LLM — pure data formatting.
    """
    entities = workflow_state.get("collected_entities", {})

    preview = {
        "vendor_id": entities.get("vendor_id"),
        "vendor_name": entities.get("vendor_resolved_name", ""),
        "project_id": entities.get("project_id"),
        "client_id": entities.get("client_id"),
        "items": entities.get("items", []),
        "due_date": entities.get("due_date"),
        "notes": entities.get("notes", ""),
        "ship_via": entities.get("ship_via", ""),
    }

    # Remove None/empty for clean preview
    preview = {k: v for k, v in preview.items() if v is not None and v != "" and v != []}

    return {
        **workflow_state,
        "draft_payload": {
            **workflow_state.get("draft_payload", {}),
            "preview": preview,
        },
    }


def execute_create_purchase_order(workflow_state: dict) -> dict:
    """
    Create the purchase order using the existing tool.
    No LLM — direct tool call.
    """
    from ai_agents.tools.purchase_order_tools import CreatePurchaseOrderTool

    tool = CreatePurchaseOrderTool()
    payload = workflow_state.get("draft_payload", {}).get("preview", {})

    if not payload.get("vendor_id"):
        return {**workflow_state, "error": "vendor_id is required to create a purchase order"}
    if not payload.get("items"):
        return {**workflow_state, "error": "At least one item is required to create a purchase order"}

    ship_via = payload.get("ship_via", "")
    notes = _append_ship_via_message(payload.get("notes", ""), ship_via)

    result = tool._run(
        vendor_id=payload["vendor_id"],
        items=payload["items"],
        project_id=payload.get("project_id"),
        client_id=payload.get("client_id"),
        due_date=payload.get("due_date"),
        notes=notes,
        ship_via=ship_via,
    )

    return {
        **workflow_state,
        "draft_payload": {
            **workflow_state.get("draft_payload", {}),
            "result": result,
        },
    }


def resolve_po_for_receiving(workflow_state: dict) -> dict:
    """
    Look up a purchase order by ID or code for shipment receiving.
    No LLM — direct DB lookup.
    """
    from purchase_order.models import Order

    entities = workflow_state.get("collected_entities", {})
    po_id = entities.get("po_id")
    po_code = entities.get("po_code")

    po = None
    if po_id:
        po = Order.objects.filter(id=po_id).first()
    elif po_code:
        po = Order.objects.filter(code__iexact=po_code).first()
        if not po:
            po = Order.objects.filter(code__icontains=po_code).first()

    if not po:
        return {**workflow_state, "needs_input": ["po_id or po_code"]}

    # Load PO items for receiving
    items = []
    for item in po.items.select_related("product").all():
        items.append({
            "id": item.id,
            "product": item.product.name if item.product else "Unknown",
            "quantity_ordered": item.quantity,
            "quantity_received": item.received_quantity or 0,
            "quantity_remaining": item.quantity - (item.received_quantity or 0),
            "unit_cost": float(item.unit_cost),
        })

    return {
        **workflow_state,
        "collected_entities": {
            **entities,
            "po_id": po.id,
            "po_code": po.code,
        },
        "draft_payload": {
            **workflow_state.get("draft_payload", {}),
            "po_items": items,
            "po_vendor": po.vendor.name if po.vendor else None,
            "po_status": po.status,
        },
    }


def build_receiving_preview(workflow_state: dict) -> dict:
    """
    Format a preview of what will be received against the PO.
    No LLM — pure data formatting.
    """
    entities = workflow_state.get("collected_entities", {})
    draft = workflow_state.get("draft_payload", {})

    preview = {
        "po_id": entities.get("po_id"),
        "po_code": entities.get("po_code"),
        "po_vendor": draft.get("po_vendor"),
        "received_items": entities.get("received_items", []),
        "notes": entities.get("notes", ""),
    }

    return {
        **workflow_state,
        "draft_payload": {
            **draft,
            "preview": preview,
        },
    }


def execute_receive_shipment(workflow_state: dict) -> dict:
    """
    Execute shipment receiving against a PO using the existing tool.
    No LLM — direct tool call.
    """
    from ai_agents.tools.purchase_order_tools import ReceiveShipmentTool

    tool = ReceiveShipmentTool()
    entities = workflow_state.get("collected_entities", {})

    po_id = entities.get("po_id")
    received_items = entities.get("received_items", [])

    if not po_id:
        return {**workflow_state, "error": "po_id is required for receiving"}
    if not received_items:
        return {**workflow_state, "error": "At least one item with received quantity is required"}

    result = tool._run(
        order_id=po_id,
        received_items=received_items,
        notes=entities.get("notes", ""),
    )

    return {
        **workflow_state,
        "draft_payload": {
            **workflow_state.get("draft_payload", {}),
            "result": result,
        },
    }
