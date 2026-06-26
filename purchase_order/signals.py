from django.db.models.signals import post_save
from django.dispatch import receiver

from project.constants import TaskStatusChoices
from project.models import Task
from purchase_order.constants import OrderStatusChoices
from purchase_order.models import Order
from purchase_order.services.customer_order_status import (
    get_customer_order_ids_for_po,
    set_customer_order_po_received_if_all_pos_processed,
)
from user.models import User


def _get_user_to_process_po_delivery() -> User | None:
    return User.objects.filter(
        is_active=True,
        additional_roles__warehouse_process_po_delivery=True,
    ).first()


@receiver(post_save, sender="purchase_order.Order")
def create_task_to_process_po(sender, instance: Order, **kwargs):
    """
    Create a task to process the delivery of the PO.
    The task will be assigned to the user who has the permission to process the PO delivery.
    The task will be created when the PO status is changed to DELIVERED.
    The task will be created with the status "PENDING".
    """

    if (
        not instance.task
        or instance.processed_at
        or instance.status != OrderStatusChoices.DELIVERED
    ):
        # if the new status is not `delivered`, or the PO is already processed, or there is no task, return.
        return

    if instance.is_blind_shipping:
        # if the PO is blind shipping, no need to create a task to process the delivery in LFB warehouse.
        # TODO: Create a Billing Badge to Jacqueline (vendor cost x 1.40 markup)
        pass
    else:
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
