from django.db.models.signals import post_save, pre_save
from django.template import Context

from notification.constants import NotificationTypeChoices
from notification.models import Notification
from project.models import Project, ProjectStatusTracking, Task
from django.utils import timezone
from django.dispatch import receiver


@receiver(pre_save, sender=Project)
def add_project_status_timing(sender, instance, *args, **kwargs):
    # populate the status at fields (<status>_at) before saving.
    if instance.status != instance._old_status:
        setattr(instance, f"{instance.status}_at", timezone.now())


@receiver(post_save, sender=Project)
def add_project_status_tracking(sender, instance: Project, created, **kwargs):
    if instance.status != instance._old_status:
        ProjectStatusTracking.objects.create(
            project=instance,
            old_status=instance._old_status,
            new_status=instance.status,
        )
        instance.notify_on_status_change()


@receiver(post_save, sender=Task)
def notify_on_task_update(sender, instance: Task, created: bool, **kwargs):
    if instance._old_assignee != instance.assignee:
        Notification.add_notification_for_type(
            notification_type=NotificationTypeChoices.TASK_ASSIGNED,
            content_object=instance,
            recipients=[instance.assignee],
            context=Context({"name": instance.assignee.name}),
        )
