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
    if instance.status == OrderStatusChoices.DELIVERED:
        Task.objects.create(
            project=instance.task.project,
            title="Process Delivery for PO {instance.code}",
            description="The delivery of the PO {instance.code} has been received. Please process the delivery.",
            status=TaskStatusChoices.PENDING,
            assignee=_get_user_to_process_po_delivery(),
        )
