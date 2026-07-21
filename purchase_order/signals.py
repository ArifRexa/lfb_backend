from decimal import Decimal

from django.contrib.contenttypes.models import ContentType
from django.db.models.signals import post_save
from django.dispatch import receiver

from ai_agents.models import Badge, BadgeType
from project.constants import TaskStatusChoices
from project.models import Task
from purchase_order.constants import OrderStatusChoices
from purchase_order.models import Order
from purchase_order.services.customer_order_status import (
    get_customer_order_ids_for_po,
    set_customer_order_po_received_if_all_pos_processed,
)
from user.models import User

BLIND_SHIPPING_BILLING_STATUSES = (
    OrderStatusChoices.SENT,
    OrderStatusChoices.IN_TRANSIT,
    OrderStatusChoices.OUT_FOR_DELIVERY,
)


def _get_user_to_process_po_delivery() -> User | None:
    return User.objects.filter(
        is_active=True,
        additional_roles__warehouse_process_po_delivery=True,
    ).first()


def _get_jacqueline_user() -> User | None:
    return User.objects.filter(email="jacqueline@wearelfb.com", is_active=True).first()


def _get_jana_user() -> User | None:
    return User.objects.filter(email="jana@wearelfb.com", is_active=True).first()


def _get_katie_user() -> User | None:
    return User.objects.filter(email="katie@wearelfb.com", is_active=True).first()


@receiver(post_save, sender="purchase_order.Order")
def create_task_to_process_po(sender, instance: Order, created: bool, **kwargs):
    """
    Create a task to process the delivery of the PO.
    The task will be assigned to the user who has the permission to process the PO delivery.
    The task will be created when the PO status is changed to DELIVERED.
    The task will be created with the status "PENDING".
    """

    if (
        not instance.task
        or instance.status != OrderStatusChoices.DELIVERED
        or instance.is_blind_shipping
        or instance.processed_at
    ):
        # Warehouse task is only for delivered non-blind POs with a parent task.
        return

    Task.objects.create(
        project=instance.task.project,
        name=f"Process Delivery for PO {instance.code}",
        description=f"The delivery of the PO <b>#{instance.code}</b> has been received. Please process the delivery.",
        status=TaskStatusChoices.PENDING,
        assignee=_get_user_to_process_po_delivery(),
        purchase_order=instance,
    )


@receiver(post_save, sender="purchase_order.Order")
def update_co_status_to_po_received_at_warehouse(sender, instance: Order, **kwargs):
    """
    When a PO is marked processed, check every linked customer order. If all of its
    POs are processed, move the CO to PO_RECEIVED.
    """
    if instance.status == OrderStatusChoices.PROCESSED:
        for co_id in get_customer_order_ids_for_po(instance):
            set_customer_order_po_received_if_all_pos_processed(co_id)


@receiver(post_save, sender="purchase_order.Order")
def create_task_to_track_blind_shipment(
    sender, instance: Order, created: bool, **kwargs
):
    """
    Creation of a monitoring task for Jana when a blind ship order is detected.

    Create a task format: 'Track blind shipment for {PO} — vendor is shipping directly to {location}.'.
    Ensure task is assigned to Jana.
    """
    if created and instance.is_blind_shipping:
        task = Task.objects.create(
            project=instance.task.project,
            name=f"Track blind shipment for {instance.name or f'#PO-{instance.code}'} — vendor is shipping directly to {instance.ship_to_address.name}.",
            description=f"Track blind shipment for {instance.name or f'#PO-{instance.code}'} — vendor is shipping directly to {instance.ship_to_address.name}.",
            status=TaskStatusChoices.PENDING,
            assignee=_get_jana_user(),
            purchase_order=instance,
        )
        return task


@receiver(post_save, sender="purchase_order.Order")
def create_badge_for_returned_blind_shipment(sender, instance: Order, **kwargs):
    if instance.is_blind_shipping and instance.status == OrderStatusChoices.RETURNED:
        content_type = ContentType.objects.get_for_model(instance)
        if instance.status == OrderStatusChoices.RETURNED:
            routed_users = [u for u in (_get_katie_user(), _get_jana_user()) if u]
            if not routed_users:
                return

            if Badge.objects.filter(
                content_type=content_type,
                object_id=instance.pk,
                rule_key="drop_ship_failure",
                resolved_at__isnull=True,
            ).exists():
                return

            badge = Badge.objects.create(
                badge_type=BadgeType.BLOCKING,
                content_type=content_type,
                object_id=instance.pk,
                description=(
                    f"Drop-ship PO #{instance.code} returned. "
                    "Action required: reship or cancel/refund."
                ),
                rule_key="drop_ship_failure",
                owner=routed_users[0],
            )
            badge.routed_to.set(routed_users)
            return

        if instance.status not in BLIND_SHIPPING_BILLING_STATUSES:
            return

        jacqueline = _get_jacqueline_user()
        if not jacqueline:
            return

        vendor_cost = instance.total
        markup_amount = vendor_cost * Decimal("1.40")

        if Badge.objects.filter(
            content_type=content_type,
            object_id=instance.pk,
            rule_key="blind_shipping_billing",
            resolved_at__isnull=True,
        ).exists():
            return

        badge = Badge.objects.create(
            badge_type=BadgeType.WARNING,
            content_type=content_type,
            object_id=instance.pk,
            description=(
                f"Blind shipping PO #{instance.code} {instance.status}. "
                f"Bill client: vendor cost ${vendor_cost:.2f} x 1.40 markup = ${markup_amount:.2f}"
            ),
            rule_key="blind_shipping_billing",
            owner=jacqueline,
        )
        return badge
