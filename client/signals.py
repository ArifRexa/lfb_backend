from django.db.models.signals import post_save
from django.dispatch import receiver

from client.constants import OrderStatusChoices, ShipmentStatusChoices
from client.integrations.shipstation import create_shipstation_order_for_shipment
from client.models import Order, Shipment
from client.services.shipment_creation import create_pending_shipment_for_customer_order
from project.constants import TaskStatusChoices
from project.models import Task
from user.models import User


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
