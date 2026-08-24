import logging
from typing import Any

from django.db.models.signals import post_save
from django.dispatch import receiver

from client.constants import (
    OrderStatusChoices,
    RestockSuggestionStatusChoices,
    ShipmentStatusChoices,
)
from client.integrations.shipstation import (
    create_or_update_shipstation_order_for_shipment,
)
from client.models import (
    ClientMembership,
    ClientProfile,
    ClientTeamRoleChoices,
    OnboardingChecklist,
    Order,
    RestockSuggestion,
    Shipment,
    default_onboarding_steps,
    default_permissions_for,
)
from client.services.restock_suggestion import format_restock_week_label
from client.services.shipment_creation import create_pending_shipment_for_customer_order
from notification.models import Notification
from project.constants import TaskStatusChoices
from project.models import Task
from user.lookups import (
    get_jacqueline_user,
    get_katie_user,
    get_user_to_process_shipment,
)

logger = logging.getLogger(__name__)


@receiver(post_save, sender=Order)
def create_shipment_for_customer_order_on_po_received(
    sender, instance: Order, created: bool, **kwargs
):
    has_all_po_received = instance.purchase_orders.filter(
        # processed_at__isnull=False
        delivered_at__isnull=False  # TODO: for now using delivered_at, ideally should use processed_at but LFB refuses to use PO delivery processing workflow
    ).exists()

    if not created:
        return
    if (
        instance.status != OrderStatusChoices.PO_RECEIVED
        or instance.shipments.exists()
        or not instance.project_id
    ):
        return
    if not instance.is_restock_order and not has_all_po_received:
        # if the order is not a restock order, all POs must be received before creating a shipment
        return
    shipment = create_pending_shipment_for_customer_order(instance)
    shipstation_shipment = create_or_update_shipstation_order_for_shipment(shipment)

    Task.objects.create(
        project_id=instance.project_id,
        name=f"Process Shipment for Customer Order #{instance.code}",
        description=f"Process shipment for order: {instance.code}.",
        status=TaskStatusChoices.PENDING,
        customer_order=instance,
        shipment=shipment,
        assignee=get_katie_user(),
    )


SHIPSTATION_ECHO_FIELDS = frozenset(
    {
        "shipstation_data",
        "shipstation_shipment_id",
        "shipstation_sales_order_id",
        "is_shipstation_order",
        "tracking_number",
        "updated_at",
    }
)


# @receiver(post_save, sender=Shipment)
# def update_shipstation_shipment_on_shipment_update(
#     sender, instance: Shipment, created: bool, **kwargs
# ):
#     if not instance.is_shipstation_order:
#         return

#     update_fields = kwargs.get("update_fields")
#     if update_fields is not None and set(update_fields).issubset(
#         SHIPSTATION_ECHO_FIELDS
#     ):
#         return

#     create_or_update_shipstation_order_for_shipment(instance)


@receiver(post_save, sender=ClientProfile)
def seed_onboarding_checklist(
    sender: Any,
    instance: ClientProfile,
    created: bool,
    *args: Any,
    **kwargs: Any,
):
    """Seed one OnboardingChecklist row when a ClientProfile is first created."""
    if not created:
        return
    try:
        OnboardingChecklist.objects.get_or_create(
            client=instance,
            defaults={
                "steps": default_onboarding_steps(is_one_off=instance.is_one_off)
            },
        )
    except Exception as exc:  # pragma: no cover — defensive
        logger.error(
            "Failed to seed OnboardingChecklist for client %s: %s", instance.pk, exc
        )


@receiver(post_save, sender=ClientProfile)
def seed_owner_membership(
    sender: Any,
    instance: ClientProfile,
    created: bool,
    *args: Any,
    **kwargs: Any,
):
    """Give the ClientProfile's linked User an Owner ClientMembership.

    Phase 2 tenancy: every CLIENT User needs a membership row. The owner
    user gets Owner role by default. Idempotent so re-saves don't create
    duplicates.
    """
    if not created:
        return
    try:
        ClientMembership.objects.get_or_create(
            client=instance,
            user=instance.user,
            defaults={
                "role": ClientTeamRoleChoices.OWNER,
                "permissions": default_permissions_for(ClientTeamRoleChoices.OWNER),
            },
        )
    except Exception as exc:  # pragma: no cover — defensive
        logger.error(
            "Failed to seed Owner membership for client %s: %s", instance.pk, exc
        )


@receiver(post_save, sender=Order)
def auto_complete_first_order_step(
    sender: Any,
    instance: Order,
    created: bool,
    *args: Any,
    **kwargs: Any,
):
    """Auto-mark 'first_order' step done when a client's first Order is created."""
    if not created or not instance.client:
        return
    try:
        profile = getattr(instance.client, "client_profile", None)
        if not profile:
            return
        checklist = getattr(profile, "onboarding", None)
        if not checklist or checklist.is_complete:
            return
        if checklist.mark_step_done("first_order"):
            checklist.save(
                update_fields=["steps", "is_complete", "completed_at", "updated_at"]
            )
    except Exception as exc:  # pragma: no cover — defensive
        logger.error("Failed to auto-complete first_order step: %s", exc)


@receiver(post_save, sender=Shipment)
def send_shipping_confirmation_email_and_notification_to_customer(
    sender, instance: Shipment, **kwargs
):
    if instance.status != instance._old_status:
        if (
            instance.status == ShipmentStatusChoices.ACCEPTED
            and not instance.accepted_at
        ):
            pass
        if (
            instance.status == ShipmentStatusChoices.IN_TRANSIT
            and not instance.in_transit_at
        ):
            pass


@receiver(post_save, sender=RestockSuggestion)
def send_restock_suggestion_notification(sender, instance: RestockSuggestion, **kwargs):
    owner = get_jacqueline_user()  # Jacqueline oversees all restock suggestions
    client = instance.client
    week_label = format_restock_week_label(instance.date)

    if instance.status != instance._old_status:
        if instance.status == RestockSuggestionStatusChoices.EMAIL_SENT:
            Notification.add_notification(
                title=f"New restock suggestion ready for {week_label}",
                content_object=instance,
                recipients=[client],
            )
        elif instance.status == RestockSuggestionStatusChoices.APPROVED:
            Notification.add_notification(
                title=f"Restock suggestion for {week_label} approved by LFB",
                content_object=instance,
                recipients=[client],
            )
        elif instance.status == RestockSuggestionStatusChoices.CLIENT_APPROVED:
            Notification.add_notification(
                title=(f"{client.name} approved restock suggestion for {week_label}"),
                content_object=instance,
                recipients=[owner],
            )
        elif instance.status == RestockSuggestionStatusChoices.REJECTED:
            Notification.add_notification(
                title=(
                    f"Restock suggestion for {client.name}, {week_label} was rejected"
                ),
                content_object=instance,
                recipients=[owner],
            )


@receiver(post_save, sender=Shipment)
def update_order_status_on_shipment_update(sender, instance: Shipment, **kwargs):
    """
    update the CO status on shipment status update
    """

    def _check_existing_shipments_statuses(order: Order) -> bool:
        return not order.shipments.exclude(
            status=ShipmentStatusChoices.DELIVERED
        ).exists()

    if not instance.order_id or instance.status == instance._old_status:
        return

    order = instance.order
    in_progress = {
        ShipmentStatusChoices.PENDING,
        ShipmentStatusChoices.PLACED,
        ShipmentStatusChoices.ACCEPTED,
        ShipmentStatusChoices.IN_TRANSIT,
        ShipmentStatusChoices.OUT_FOR_DELIVERY,
    }

    if instance.status in in_progress:
        new_status = OrderStatusChoices.IN_DELIVERY
    elif instance.status == ShipmentStatusChoices.DELIVERED:
        new_status = (
            OrderStatusChoices.DELIVERED
            if _check_existing_shipments_statuses(order)
            else OrderStatusChoices.IN_DELIVERY
        )
    else:
        return

    if order.status == new_status:
        return

    order.status = new_status
    order.save(update_fields=["status", f"{new_status}_at"])
