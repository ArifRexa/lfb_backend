import os

from django.db.models.signals import post_save, pre_save
from django.dispatch import receiver

from activity_log.constants import ActivityType
from activity_log.services import ActivityService
from project.constants import ProductionStageChoices, TaskStatusChoices
from project.models import Task, TaskAsset


@receiver(pre_save, sender=Task)
def task_pre_save(sender, instance, **kwargs):
    if not instance.pk:
        instance._activity_old_status = None
        instance._activity_old_production_stage = ""
        return

    old = (
        Task._base_manager.filter(pk=instance.pk)
        .values("status", "production_stage")
        .first()
    )
    if old is None:
        instance._activity_old_status = None
        instance._activity_old_production_stage = ""
        return

    instance._activity_old_status = old["status"]
    instance._activity_old_production_stage = old["production_stage"] or ""


@receiver(post_save, sender=Task)
def task_post_save(sender, instance, created, **kwargs):
    if created:
        ActivityService.create(
            target=instance,
            activity_type=ActivityType.TASK_CREATED,
            message=f"Task '{instance.name}' created",
        )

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

    old_stage = getattr(instance, "_activity_old_production_stage", "")
    new_stage = instance.production_stage

    if old_stage != new_stage == ProductionStageChoices.IN_PRODUCTION:
        ActivityService.create(
            target=instance,
            activity_type=ActivityType.PRODUCTION_STARTED,
            message=f"Production started for task '{instance.name}'",
        )

    if old_stage != new_stage == ProductionStageChoices.COMPLETE_IN_HANDS:
        ActivityService.create(
            target=instance,
            activity_type=ActivityType.PRODUCTION_COMPLETED,
            message=f"Production completed for task '{instance.name}'",
        )


@receiver(post_save, sender=TaskAsset)
def task_asset_post_save(sender, instance, created, **kwargs):
    if not created:
        return

    asset = instance.asset
    filename = os.path.basename(getattr(asset.file, "name", "") or "file")

    ActivityService.create(
        target=instance.task,
        activity_type=ActivityType.FILE_UPLOADED,
        message=f"File '{filename}' uploaded to task '{instance.task.name}'",
        metadata={
            "task_asset_id": instance.pk,
            "asset_id": instance.asset_id,
            "filename": filename,
            "entry_type": instance.entry_type,
        },
    )
