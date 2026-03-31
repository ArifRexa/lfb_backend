"""
Deterministic handlers for billing/invoice workflows.

Plain Python functions — no LLM calls, no async.
Each receives workflow_state dict and returns updated workflow_state dict.
"""

import logging

logger = logging.getLogger(__name__)


def resolve_project_for_invoice(workflow_state: dict) -> dict:
    """
    Look up project by ID or code for invoice creation.
    No LLM — direct DB lookup.
    """
    from project.models import Project

    entities = workflow_state.get("collected_entities", {})
    project_id = entities.get("project_id")
    project_code = entities.get("project_code")

    project = None
    if project_id:
        project = Project.objects.filter(id=project_id).first()
    elif project_code:
        project = Project.objects.filter(code__iexact=project_code).first()
        if not project:
            project = Project.objects.filter(code__icontains=project_code).first()

    if not project:
        return {**workflow_state, "needs_input": ["project_id or project_code"]}

    return {
        **workflow_state,
        "collected_entities": {
            **entities,
            "project_id": project.id,
            "project_code": project.code,
            "project_name": project.name,
            "client_id": project.client_id,
            "client_name": project.client.name if project.client else None,
            "hourly_rate": float(project.hourly_rate) if project.hourly_rate else None,
        },
    }


def get_billable_items(workflow_state: dict) -> dict:
    """
    Fetch billable items for a project — order items grouped by product.
    No LLM — direct DB query.
    """
    from ai_agents.tools.billing_tools import GetBillableProjectsTool

    entities = workflow_state.get("collected_entities", {})
    project_id = entities.get("project_id")

    if not project_id:
        return {**workflow_state, "error": "project_id is required to get billable items"}

    # Get order items linked to this project
    from purchase_order.models import Order

    orders = Order.objects.filter(
        project_id=project_id
    ).prefetch_related("items__product").all()

    billable_items = []
    for order in orders:
        for item in order.items.all():
            billable_items.append({
                "order_code": order.code,
                "product": item.product.name if item.product else "Unknown",
                "product_id": item.product_id,
                "quantity": item.quantity,
                "unit_cost": float(item.unit_cost),
                "amount": float(item.amount) if item.amount else None,
            })

    return {
        **workflow_state,
        "draft_payload": {
            **workflow_state.get("draft_payload", {}),
            "billable_items": billable_items,
        },
    }


def build_invoice_preview(workflow_state: dict) -> dict:
    """
    Format a preview card for the invoice from collected entities.
    No LLM — pure data formatting.
    """
    entities = workflow_state.get("collected_entities", {})

    preview = {
        "project_id": entities.get("project_id"),
        "project_name": entities.get("project_name", ""),
        "client_id": entities.get("client_id"),
        "client_name": entities.get("client_name", ""),
        "product_lines": entities.get("product_lines", []),
        "vendor_service_lines": entities.get("vendor_service_lines", []),
        "additional_fee_lines": entities.get("additional_fee_lines", []),
        "task_lines": entities.get("task_lines", []),
        "notes": entities.get("notes", ""),
        "due_date": entities.get("due_date"),
        "tax_type": entities.get("tax_type"),
        "tax_value": entities.get("tax_value"),
        "discount_type": entities.get("discount_type"),
        "discount_value": entities.get("discount_value"),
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


def execute_create_invoice(workflow_state: dict) -> dict:
    """
    Create the invoice record.
    No LLM — direct DB operation.
    """
    from billing.models import Invoice
    from django.utils import timezone

    entities = workflow_state.get("collected_entities", {})
    preview = workflow_state.get("draft_payload", {}).get("preview", {})

    project_id = preview.get("project_id") or entities.get("project_id")
    client_id = preview.get("client_id") or entities.get("client_id")

    if not project_id:
        return {**workflow_state, "error": "project_id is required to create an invoice"}

    try:
        invoice = Invoice(
            project_id=project_id,
            client_id=client_id,
            status="draft",
            bill_date=timezone.now().date(),
            due_date=preview.get("due_date"),
            notes=preview.get("notes", ""),
        )
        invoice.save()

        # Create product line items if provided
        product_lines = preview.get("product_lines", [])
        if product_lines:
            from billing.models import InvoiceProductLineItem
            for pl in product_lines:
                InvoiceProductLineItem.objects.create(
                    invoice=invoice,
                    product_id=pl.get("product_id"),
                    quantity=pl.get("quantity", 1),
                    unit_price=pl.get("unit_price", 0),
                    unit_cost=pl.get("unit_cost", 0),
                    is_taxable=pl.get("is_taxable", False),
                )

        # Create task line items if provided
        task_lines = preview.get("task_lines", [])
        if task_lines:
            from billing.models import InvoiceTaskLine
            for tl in task_lines:
                InvoiceTaskLine.objects.create(
                    invoice=invoice,
                    task_id=tl.get("task_id"),
                    description=tl.get("description", ""),
                    elapsed_hour=tl.get("elapsed_hour", 0),
                    hourly_rate=tl.get("hourly_rate", 0),
                    is_taxable=tl.get("is_taxable", False),
                )

        result = {
            "success": True,
            "invoice_id": invoice.id,
            "invoice_code": invoice.code,
            "message": f"Invoice {invoice.code} created as draft for project {entities.get('project_name', project_id)}",
        }

    except Exception as e:
        logger.error("Failed to create invoice: %s", str(e))
        result = {"error": f"Failed to create invoice: {str(e)}"}

    return {
        **workflow_state,
        "draft_payload": {
            **workflow_state.get("draft_payload", {}),
            "result": result,
        },
    }
