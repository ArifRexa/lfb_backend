"""
PO Pre-Population Service

Given a Task that is linked to a customer order and project,
build a pre-populated PO draft so Jana doesn't have to type it manually.

Due date formula (client spec):
    due_date = in_hands_date - vendor.lead_time_days - 2 buffer days
"""

from datetime import timedelta
from typing import Optional

from django.utils import timezone


def calculate_po_due_date(in_hands_date, vendor):
    """
    Returns (due_date, warning_message | None).

    Tolerance rules:
    - Calculated date in the past → warning
    - Less than 3 days remaining  → tight-timeline warning
    - No lead_time_days on vendor → (None, advisory)
    """
    BUFFER_DAYS = 2

    if not in_hands_date:
        return None, "No in-hands date set on the project — set one so due date can be calculated."

    if not vendor:
        return None, "No vendor selected yet — select a vendor to auto-calculate due date."

    if not vendor.lead_time_days:
        return None, (
            f"Vendor '{vendor.name}' has no lead time configured. "
            "Set lead_time_days on the vendor to enable auto-calculation."
        )

    due_date = in_hands_date - timedelta(days=vendor.lead_time_days + BUFFER_DAYS)
    today = timezone.now().date()

    if due_date < today:
        warning = (
            f"Timeline issue: in-hands date {in_hands_date.strftime('%b %d')} requires "
            f"PO by {due_date.strftime('%b %d')}, which is already past. "
            f"Vendor needs {vendor.lead_time_days} days + {BUFFER_DAYS}-day buffer."
        )
        return due_date, warning

    days_remaining = (due_date - today).days
    if days_remaining < 3:
        warning = (
            f"Tight timeline: only {days_remaining} day(s) until PO must ship "
            f"({due_date.strftime('%b %d')}). Vendor needs {vendor.lead_time_days} days + {BUFFER_DAYS}-day buffer."
        )
        return due_date, warning

    return due_date, None


class POPrePopulator:
    """
    Builds a pre-populated PO draft from a Task that has a linked customer_order and project.
    """

    def build_po_draft(self, task) -> dict:
        """
        Returns a dict of pre-populated PO fields.
        Frontend uses this to fill the PO creation form.
        """
        project = task.project
        customer_order = task.customer_order

        items = self._get_items(customer_order)
        in_hands_date = self._get_in_hands_date(project)
        vendor = self._suggest_vendor(task, items)
        due_date, due_date_warning = calculate_po_due_date(in_hands_date, vendor)
        ship_via = self._suggest_ship_via(vendor)

        return {
            "vendor_id": vendor.id if vendor else None,
            "vendor_name": vendor.name if vendor else None,
            "vendor_lead_time_days": vendor.lead_time_days if vendor else None,
            "items": items,
            "in_hands_date": str(in_hands_date) if in_hands_date else None,
            "due_date": str(due_date) if due_date else None,
            "due_date_warning": due_date_warning,
            "ship_via": ship_via,
            "ship_to_name": getattr(project, "ship_to_name", "") if project else "",
            "ship_to_address": getattr(project, "ship_to_address", "") if project else "",
            "ship_to_city": getattr(project, "ship_to_city", "") if project else "",
            "ship_to_state": getattr(project, "ship_to_state", "") if project else "",
            "ship_to_zip": getattr(project, "ship_to_zip", "") if project else "",
            "project_id": project.id if project else None,
            "project_code": project.code if project else None,
            "project_name": project.name if project else None,
            "task_id": task.id,
            "customer_order_id": customer_order.id if customer_order else None,
        }

    def _get_items(self, customer_order) -> list:
        if not customer_order:
            return []

        items = []
        for co_item in customer_order.items.select_related("product").all():
            items.append({
                "product_id": co_item.product_id,
                "product_name": co_item.product.name if co_item.product else "",
                "quantity": co_item.quantity,
                "color": co_item.color or "",
                "unit_cost": str(co_item.unit_cost) if co_item.unit_cost else None,
                "client_order_item_id": co_item.id,
            })
        return items

    def _get_in_hands_date(self, project) -> Optional[object]:
        if not project:
            return None
        return project.desired_due_date or project.est_end_date

    def _suggest_vendor(self, task, items):
        """
        Try to find a vendor suggestion:
        1. Check product supplier on each CO item
        2. Fall back to last vendor used on a PO for this project
        """
        from inventory.models import Product
        from purchase_order.models import Order as POOrder

        for item in items:
            product_id = item.get("product_id")
            if product_id:
                try:
                    product = Product.objects.select_related("supplier").get(id=product_id)
                    if hasattr(product, "supplier") and product.supplier:
                        return product.supplier
                except Product.DoesNotExist:
                    pass

        # Fall back: last PO on this project's tasks
        if task.project_id:
            last_po = (
                POOrder.objects.filter(tasks__project_id=task.project_id)
                .select_related("vendor")
                .order_by("-created_at")
                .first()
            )
            if last_po and last_po.vendor:
                return last_po.vendor

        return None

    def _suggest_ship_via(self, vendor) -> str:
        """Use the ship_via from the most recent PO to this vendor."""
        from purchase_order.models import Order as POOrder

        if not vendor:
            return ""
        last_po = (
            POOrder.objects.filter(vendor=vendor, ship_via__gt="")
            .order_by("-created_at")
            .first()
        )
        return last_po.ship_via if last_po else ""
