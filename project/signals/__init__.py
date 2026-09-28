import logging

from django.db.models import Q
from django.db.models.signals import post_save, pre_save
from django.dispatch import receiver
from django.template import Context, Template
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from notification.constants import NotificationTypeChoices
from notification.models import Notification
from project.constants import ProjectStatusChoices, TaskStatusChoices
from project.models import (
    Project,
    ProjectStatusTracking,
    Task,
    TaskComment,
    TaskStatusTracking,
    TimeTracker,
)
from project.signals.notifiy import (
    notify_on_project_status_change,
    notify_on_task_update,
)
from project.utils import extract_mentions
from user.constants import UserRoleChoices
from user.models import User

__all__ = [
    "notify_on_project_status_change",
    "notify_on_task_update",
]

SUBTASKS_PARENT_TASK_SYNC_MAP = {
    (
        TaskStatusChoices.SUBMITTED,
        TaskStatusChoices.REVIEW,
        TaskStatusChoices.REVISIONS_REQUIRED,
    ): TaskStatusChoices.SUBMITTED,
    (
        TaskStatusChoices.IN_PROGRESS,
        TaskStatusChoices.BLOCKED,
        TaskStatusChoices.PAUSED,
    ): TaskStatusChoices.IN_PROGRESS,
}

SUBTASKS_PARENT_TASK_ALL_MATCH_MAP = {
    (TaskStatusChoices.COMPLETED,): TaskStatusChoices.COMPLETED,
    (TaskStatusChoices.CANCELLED,): TaskStatusChoices.CANCELLED,
}


@receiver(pre_save, sender=Project)
def add_project_status_timing(sender, instance, *args, **kwargs):
    # populate the status at fields (<status>_at) before saving.
    if instance.status != instance._old_status:
        setattr(instance, f"{instance.status}_at", timezone.now())


@receiver(signal=post_save, sender=Project)
def add_project_status_tracking(sender, instance: Project, created, *args, **kwargs):
    # Only create tracking record if project is newly created or status has changed
    if created or instance._old_status != instance.status:
        ProjectStatusTracking.objects.create(
            project=instance,
            old_status=instance._old_status or "",
            new_status=instance.status,
        )


@receiver(signal=post_save, sender=Project)
def trigger_product_order_on_approval(
    sender, instance: Project, created, *args, **kwargs
):

    if created:
        return
    # Check if status changed from PENDING to APPROVED_BY_OWNER
    if (
        instance._old_status == ProjectStatusChoices.PENDING
        and instance.status == ProjectStatusChoices.APPROVED_BY_OWNER
    ):
        try:
            from ai_agents.tasks import generate_product_order_from_project_task

            # Trigger async Celery task (non-blocking)
            generate_product_order_from_project_task.delay(instance.id)

        except Exception as e:
            print(
                f"⚠️ Failed to queue product order generation for {instance.code}: {e}"
            )


@receiver(signal=post_save, sender=Task)
def add_task_status_tracking(sender, instance: Task, created, *args, **kwargs):
    if (
        created
        or instance._old_status != instance.status
        or instance._old_assignee != instance.assignee
        or instance._old_due_at != instance.due_at
        or instance._old_is_billable != instance.is_billable
    ):
        task_tracking = TaskStatusTracking(
            task=instance,
            old_status=instance._old_status or "",
            new_status=instance.status,
            old_assignee=instance._old_assignee,
            new_assignee=instance.assignee,
            old_due_at=instance._old_due_at,
            new_due_at=instance.due_at,
            old_is_billable=instance._old_is_billable,
            new_is_billable=instance.is_billable,
            comment=getattr(instance, "_blocking_reason", "") or "",
        )
        task_tracking.save()


@receiver(signal=post_save, sender=Task)
def update_project_status_on_task_update(
    sender, instance: Task, created, *args, **kwargs
):
    "when a task is created by the owner, and the project is pending, update the project status to approved by owner"

    if not created or not instance.project_id:
        return
    if getattr(instance.created_by, "role", None) != UserRoleChoices.OWNER:
        return
    project = instance.project
    if project.status != ProjectStatusChoices.PENDING:
        return
    project.status = ProjectStatusChoices.APPROVED_BY_OWNER
    project.save()


@receiver(signal=post_save, sender=TimeTracker)
def update_project_status_on_time_tracker_update(
    sender, instance: TimeTracker, created, *args, **kwargs
):
    "when a task timer is started, and the project is approved by owner, update the project status to in progress"
    if not instance.is_active or not instance.task_id:
        return
    project = instance.task.project
    if not project or project.status != ProjectStatusChoices.APPROVED_BY_OWNER:
        return
    project.status = ProjectStatusChoices.IN_PROGRESS
    project.save()
