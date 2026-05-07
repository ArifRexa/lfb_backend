"""
Deterministic handlers for address creation / update workflows.
Plain Python — no LLM calls, no async.
"""

import logging

logger = logging.getLogger(__name__)


def execute_create_address(workflow_state: dict) -> dict:
    """Create the address row from confirmed draft_payload fields."""
    from user.models import Address, User

    payload = workflow_state.get("draft_payload", {}).get("preview", {})
    if not payload:
        payload = workflow_state.get("draft_payload", {})

    required = ["address_line1", "city", "state", "postal_code"]
    for field in required:
        if not payload.get(field):
            return {
                **workflow_state,
                "error": f"Missing required field: {field}",
            }

    user_id = payload.get("user_id")
    user = None
    if user_id:
        try:
            user = User.objects.get(id=user_id)
        except User.DoesNotExist:
            return {**workflow_state, "error": f"User {user_id} not found"}

    try:
        addr = Address.objects.create(
            user=user,
            name=payload.get("name", ""),
            phone=payload.get("phone", ""),
            email=payload.get("email", ""),
            address_line1=payload["address_line1"],
            address_line2=payload.get("address_line2", ""),
            city=payload["city"],
            state=payload["state"],
            postal_code=payload["postal_code"],
            is_residential=payload.get("is_residential"),
            is_shipping_address=payload.get("is_shipping_address", True),
            is_billing_address=payload.get("is_billing_address", False),
            is_default_shipping_address=payload.get("is_default_shipping_address", False),
            is_default_billing_address=payload.get("is_default_billing_address", False),
        )
        label = f"{addr.address_line1}, {addr.city}, {addr.state} {addr.postal_code}"
        owner_note = f"attached to user {user_id}" if user_id else "LFB/system address"
        result = {
            "success": True,
            "address_id": addr.id,
            "label": label,
            "owner_note": owner_note,
            "message": f"Address created: {label} ({owner_note})",
        }
    except Exception as exc:
        logger.error("Failed to create address: %s", exc)
        result = {"success": False, "error": str(exc)}

    return {
        **workflow_state,
        "draft_payload": {**workflow_state.get("draft_payload", {}), "result": result},
    }


def execute_update_address(workflow_state: dict) -> dict:
    """Update an existing address from confirmed draft_payload fields."""
    from user.models import Address

    payload = workflow_state.get("draft_payload", {}).get("preview", {})
    if not payload:
        payload = workflow_state.get("draft_payload", {})

    address_id = payload.get("address_id")
    if not address_id:
        return {**workflow_state, "error": "address_id is required to update an address"}

    try:
        addr = Address.objects.get(id=address_id)
    except Address.DoesNotExist:
        return {**workflow_state, "error": f"Address {address_id} not found"}

    updatable = [
        "name", "phone", "email", "address_line1", "address_line2",
        "city", "state", "postal_code", "is_residential",
        "is_shipping_address", "is_billing_address",
        "is_default_shipping_address", "is_default_billing_address",
    ]
    changed = []
    for field in updatable:
        if field in payload and payload[field] is not None:
            setattr(addr, field, payload[field])
            changed.append(field)

    if not changed:
        result = {"success": True, "message": "No fields changed.", "address_id": address_id}
    else:
        try:
            addr.save(update_fields=changed + ["updated_at"])
            label = f"{addr.address_line1}, {addr.city}, {addr.state} {addr.postal_code}"
            result = {
                "success": True,
                "address_id": addr.id,
                "label": label,
                "fields_updated": changed,
                "message": f"Address {addr.id} updated: {', '.join(changed)}",
            }
        except Exception as exc:
            logger.error("Failed to update address: %s", exc)
            result = {"success": False, "error": str(exc)}

    return {
        **workflow_state,
        "draft_payload": {**workflow_state.get("draft_payload", {}), "result": result},
    }
