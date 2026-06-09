from django.db.models.signals import post_save, pre_save
from django.dispatch import receiver

from activity_log.constants import ActivityType
from activity_log.services import ActivityService
from project.constants import TaskStatusChoices
from project.models import Task


@receiver(pre_save, sender=Task)
def task_pre_save(sender, instance, **kwargs):
    if not instance.pk:
        instance._activity_old_status = None
        return

    try:
        old = Task.objects.only("status").get(pk=instance.pk)
        instance._activity_old_status = old.status
    except Task.DoesNotExist:
        instance._activity_old_status = None


@receiver(post_save, sender=Task)
def task_post_save(sender, instance, created, **kwargs):
    if created:
        ActivityService.create(
            target=instance,
            activity_type=ActivityType.TASK_CREATED,
            message=f"Task '{instance.name}' created",
        )
        return

    old_status = getattr(instance, "_activity_old_status", None)
    if (
        old_status != TaskStatusChoices.COMPLETED
        and instance.status == TaskStatusChoices.COMPLETED
    ):
        ActivityService.create(
            target=instance,
            activity_type=ActivityType.TASK_COMPLETED,
            message=f"Task '{instance.name}' completed",
        )
