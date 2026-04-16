"""
Inventory Reorder Service for LFB Scout.

Handles:
1. Automated low-stock detection based on alert_on_quantity thresholds
2. Reorder recommendation generation (for HB stores and internal use)
3. Scheduled stock level checks via Celery beat

REORDER LOGIC:
- Each Product has an `alert_on_quantity` field (already in codebase)
- When quantity <= alert_on_quantity, generate a notification + task
- For Hattie B's stores: generate a standardized reorder email template
- Reorder suggestions are based on:
  - Current stock level
  - alert_on_quantity threshold
  - Vendor lead_time_days
  - Historical velocity (future: calculate from StockMovement history)

INTEGRATION POINTS:
- inventory.models.Product (existing) — has alert_on_quantity, supplier FK
- inventory.models.StockMovement (existing) — audit trail for velocity calc
- notification.models.Notification (existing) — alerts
- project.models.Task (existing) — creates restock tasks
- purchase_order.models.Vendor (existing) — lead_time_days

ADD TO: inventory/services/reorder.py (new file)
"""

import logging
from collections import defaultdict
from datetime import timedelta
from decimal import Decimal
from typing import Optional

from django.db import transaction
from django.db.models import Sum, F, Q
from django.utils import timezone

from inventory.models import Product, InventoryLocation, StockMovement
from notification.constants import NotificationTypeChoices
from notification.models import Notification
from project.constants import TaskStatusChoices
from project.models import Task
from purchase_order.models import Vendor
from user.constants import UserRoleChoices
from user.models import User

logger = logging.getLogger(__name__)


class ReorderService:
    """
    Checks inventory levels and generates reorder alerts/recommendations.

    Usage:
        service = ReorderService()

        # Check all products
        alerts = service.check_all_stock_levels()

        # Check a specific client's products
        alerts = service.check_client_stock(client_user)

        # Generate reorder recommendation for a product
        rec = service.generate_reorder_recommendation(product)

        # Generate Hattie B's store reorder email
        email_data = service.generate_store_reorder_email(store_client)
    """

    def check_all_stock_levels(self) -> list[dict]:
        """
        Check all products with alert_on_quantity set.
        Returns list of products that are at or below threshold.
        """
        products = (
            Product.objects.filter(
                alert_on_quantity__isnull=False,
                parent__isnull=False,  # only check variants, not parents
            )
            .select_related("parent", "supplier", "client")
            .prefetch_related("inventory_locations")
        )

        alerts = []
        for product in products:
            qty = product.quantity
            if qty <= product.alert_on_quantity:
                alert = {
                    "product_id": product.pk,
                    "product_name": (
                        f"{product.parent.name}: {product.name}"
                        if product.parent
                        else product.name
                    ),
                    "current_quantity": qty,
                    "alert_threshold": product.alert_on_quantity,
                    "vendor": product.supplier.name if product.supplier else "Unknown",
                    "lead_time_days": (
                        product.supplier.lead_time_days if product.supplier else None
                    ),
                    "client": product.client.name if product.client else None,
                }
                alerts.append(alert)

        return alerts

    @transaction.atomic
    def create_restock_alerts(self, alerts: list[dict]) -> int:
        """
        Create Task + Notification for each low-stock alert.
        Returns count of alerts created.
        """
        managers = User.objects.filter(
            role=UserRoleChoices.PRODUCTION_LEAD,
            is_active=True,
        ).order_by("id")

        if not managers.exists():
            logger.warning("No active PRODUCTION_LEAD users found for restock alerts")
            return 0

        assignee = managers.first()
        created = 0

        for alert in alerts:
            # Check if an open restock task already exists for this product
            existing_task = Task.objects.filter(
                name__startswith=f"Restock {alert['product_name']}",
                status__in=[TaskStatusChoices.PENDING, TaskStatusChoices.IN_PROGRESS],
            ).exists()

            if existing_task:
                continue

            description = (
                f"Inventory for {alert['product_name']} is at {alert['current_quantity']} units "
                f"(threshold: {alert['alert_threshold']}). "
                f"Vendor: {alert['vendor']}."
            )
            if alert.get("lead_time_days"):
                description += f" Vendor lead time: {alert['lead_time_days']} days."

            Task.objects.create(
                name=f"Restock {alert['product_name']}",
                description=description,
                status=TaskStatusChoices.PENDING,
                assignee=assignee,
            )

            Notification.add_notification(
                title=f"Low stock: {alert['product_name']}",
                message=description,
                notification_type=NotificationTypeChoices.LOW_STOCK_ALERT,
                recipients=managers,
            )
            created += 1

        return created

    def generate_reorder_recommendation(self, product: Product) -> dict:
        """
        Generate a reorder recommendation for a product.

        Calculates suggested reorder quantity based on:
        - Current stock vs threshold
        - Velocity from last 30 days of StockMovement data
        - Vendor lead time
        """
        current_qty = product.quantity
        threshold = product.alert_on_quantity or 0

        # Calculate velocity: units consumed per day over last 30 days
        thirty_days_ago = timezone.now() - timedelta(days=30)
        movements = StockMovement.objects.filter(
            product=product,
            movement_type="shipment_out",
            performed_at__gte=thirty_days_ago,
        ).aggregate(total_out=Sum("quantity_delta"))

        total_out = abs(movements["total_out"] or 0)
        daily_velocity = total_out / 30 if total_out > 0 else 0

        # Vendor lead time
        lead_time = (
            product.supplier.lead_time_days if product.supplier and product.supplier.lead_time_days else 7
        )

        # Suggested reorder: enough to cover lead time + 30-day buffer
        buffer_days = lead_time + 30
        suggested_qty = max(
            int(daily_velocity * buffer_days) - current_qty,
            threshold * 2,  # minimum: 2x the threshold
        )
        suggested_qty = max(suggested_qty, 0)

        return {
            "product_id": product.pk,
            "product_name": product.parent.name + ": " + product.name if product.parent else product.name,
            "current_quantity": current_qty,
            "threshold": threshold,
            "daily_velocity": round(daily_velocity, 2),
            "lead_time_days": lead_time,
            "suggested_reorder_qty": suggested_qty,
            "vendor": product.supplier.name if product.supplier else "Unknown",
            "vendor_id": product.supplier_id,
            "estimated_cost": (
                str(product.unit_cost * suggested_qty)
                if product.unit_cost
                else "N/A"
            ),
        }

    def generate_store_reorder_email(
        self, client_user, threshold_multiplier: float = 1.5
    ) -> dict:
        """
        Generate a standardized reorder recommendation email for a client store
        (e.g., Hattie B's Nashville, Hattie B's Wrigleyville).

        Returns structured data that can be formatted into an email.
        """
        products = (
            Product.objects.filter(
                client=client_user,
                alert_on_quantity__isnull=False,
                parent__isnull=False,
            )
            .select_related("parent", "supplier")
            .prefetch_related("inventory_locations")
        )

        recommendations = []
        for product in products:
            qty = product.quantity
            if qty <= product.alert_on_quantity * threshold_multiplier:
                rec = self.generate_reorder_recommendation(product)
                if rec["suggested_reorder_qty"] > 0:
                    recommendations.append(rec)

        return {
            "client": client_user.name,
            "client_id": client_user.pk,
            "generated_at": timezone.now().isoformat(),
            "items_needing_reorder": len(recommendations),
            "recommendations": recommendations,
        }
