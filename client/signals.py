import logging
from typing import Any

from django.db.models.signals import post_save, pre_delete
from django.dispatch import receiver

from client.constants import (
    OrderStatusChoices,
    ShipmentStatusChoices,
)
from client.integrations.shipstation import create_shipstation_order_for_shipment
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
from client.services.shipment_creation import create_pending_shipment_for_customer_order
from project.constants import TaskStatusChoices
from project.models import Task
from user.models import User

logger = logging.getLogger(__name__)


@receiver(pre_delete, sender=RestockSuggestion)
def release_active_restock_reservations_before_delete(
    sender: Any,
    instance: RestockSuggestion,
    **kwargs: Any,
):
    """Release persisted reservation markers for every Django deletion path."""
    from client.services.restock_suggestion import (
        ACTIVE_RESTOCK_STATUSES,
        synchronize_restock_reservations,
    )

    # Read and lock the current row instead of relying on the collector's
    # potentially stale instance. Persisting the cleared markers makes this
    # receiver idempotent if it is invoked more than once in one transaction.
    current = (
        RestockSuggestion.objects.select_for_update().filter(pk=instance.pk).first()
    )
    if current is None or current.status not in ACTIVE_RESTOCK_STATUSES:
        return

    current.items = synchronize_restock_reservations(
        current,
        previous_items=current.items,
        release=True,
    )
    RestockSuggestion.objects.filter(pk=current.pk).update(items=current.items)
    instance.items = current.items


def _get_user_to_process_shipment() -> User | None:
    return User.objects.filter(
        is_active=True,
        additional_roles__warehouse_process_shipment=True,
    ).first()


@receiver(post_save, sender=Order)
def create_shipment_for_customer_order_on_po_received(
    sender, instance: Order, **kwargs
):
    if (
        instance.status != OrderStatusChoices.PO_RECEIVED
        or instance.shipments.exists()
        or not instance.project_id
    ):
        return

    shipment = create_pending_shipment_for_customer_order(instance)
    shipstation_shipment = create_shipstation_order_for_shipment(shipment)

    Task.objects.create(
        project_id=instance.project_id,
        name=f"Process Shipment for Customer Order #{instance.code}",
        description=f"Process shipment for order: {instance.code}.",
        status=TaskStatusChoices.PENDING,
        customer_order=instance,
        shipment=shipment,
        assignee=_get_user_to_process_shipment(),
    )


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
