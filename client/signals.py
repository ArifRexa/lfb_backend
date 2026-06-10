from project.models import Task
from project.constants import TaskStatusChoices
from client.models import Order
from django.db.models.signals import post_save
from django.dispatch import receiver


@receiver(post_save, sender="client.Order")
def create_task_to_process_shipment(sender, instance: Order, **kwargs):
    task = Task(
        project=instance.project,
        name=f"Process Shipment for CO #{instance.code}",
        description=f"Process shipment for order: {instance.code}.",
        status=TaskStatusChoices.PENDING,
        customer_order=instance,
    )
    task.save()
