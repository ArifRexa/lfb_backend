from django.db.models.signals import post_save, pre_save
from django.dispatch import receiver

from activity_log.constants import ActivityType
from activity_log.services import ActivityService
from project.constants import ProjectStatusChoices
from project.models import Project


@receiver(pre_save, sender=Project)
def project_pre_save(sender, instance, **kwargs):
    if not instance.pk:
        instance._activity_old_status = None
        return

    try:
        old = Project.objects.only("status").get(pk=instance.pk)
        instance._activity_old_status = old.status
    except Project.DoesNotExist:
        instance._activity_old_status = None


@receiver(post_save, sender=Project)
def project_post_save(sender, instance, created, **kwargs):
    if created:
        ActivityService.create(
            target=instance,
            activity_type=ActivityType.PROJECT_CREATED,
            message=f"Project '{instance.name}' created",
        )
        return

    old_status = getattr(instance, "_activity_old_status", None)
    if old_status == instance.status:
        return

    metadata = {
        "old_status": old_status,
        "new_status": instance.status,
    }

    if instance.status == ProjectStatusChoices.COMPLETED:
        activity_type = ActivityType.PROJECT_COMPLETED
        message = f"Project '{instance.name}' completed"
    elif instance.status == ProjectStatusChoices.CANCELLED:
        activity_type = ActivityType.PROJECT_CANCELLED
        message = f"Project '{instance.name}' cancelled"
    elif instance.status == ProjectStatusChoices.ARCHIVED:
        activity_type = ActivityType.PROJECT_ARCHIVED
        message = f"Project '{instance.name}' archived"
    elif (
        old_status == ProjectStatusChoices.ARCHIVED
        and instance.status != ProjectStatusChoices.ARCHIVED
    ):
        activity_type = ActivityType.PROJECT_UNARCHIVED
        message = f"Project '{instance.name}' unarchived"
    elif old_status == ProjectStatusChoices.CANCELLED:
        activity_type = ActivityType.PROJECT_RESTORED
        message = f"Project '{instance.name}' restored"
    else:
        activity_type = ActivityType.PROJECT_STATUS_CHANGED
        old_label = ProjectStatusChoices.get_display(old_status)
        new_label = ProjectStatusChoices.get_display(instance.status)
        message = f"Project '{instance.name}' status changed from {old_label} to {new_label}"

    ActivityService.create(
        target=instance,
        activity_type=activity_type,
        message=message,
        metadata=metadata,
    )
