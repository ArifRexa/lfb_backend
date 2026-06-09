from user.constants import UserRoleChoices
from user.models import User
from project.constants import TaskStatusChoices
from purchase_order.models import Order
from project.models import Task
from django.db.models.signals import post_save
from django.dispatch import receiver
from purchase_order.constants import OrderStatusChoices


def _get_user_to_process_po_delivery() -> User | None:
    return User.objects.filter(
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
    if instance.status == OrderStatusChoices.PROCESSED:
        Task.objects.create(
            project=instance.task.project,
            title="Process Delivery for PO {instance.code}",
            description="The delivery of the PO {instance.code} has been received. Please process the delivery.",
            status=TaskStatusChoices.PENDING,
            assignee=_get_user_to_process_po_delivery(),
            purchase_order=instance,
        )
