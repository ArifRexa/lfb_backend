from django.db.models.signals import post_save, pre_save
from django.template import Context, Template

from notification.constants import NotificationTypeChoices
from notification.models import Notification
from project.constants import ProjectStatusChoices, TaskStatusChoices
from project.models import Project, ProjectStatusTracking, Task, TaskStatusTracking
from django.utils import timezone
from django.dispatch import receiver
from rest_framework.exceptions import ValidationError

from user.constants import UserRoleChoices
from user.models import User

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


def _sync_parent_status_from_subtasks(parent: Task) -> None:
    """
    When all subtasks under a parent are completed, the parent task is set to completed and completed_at is stamped (unless dependency rules would block it).
    If a parent was completed but now has any incomplete subtask, it moves back to in_progress and stamps in_progress_at (again respecting dependency rules)

    NOTE: We only auto-promote parent from AWAITING_APPROVAL to IN_PROGRESS when
    a subtask is ACTUALLY being worked on (not just created with awaiting_approval).
    This prevents AI-generated tasks from being auto-promoted before PM approval.
    """

    if parent.status in {
        TaskStatusChoices.CANCELLED,
        TaskStatusChoices.ARCHIVED,
    }:
        return

    if not parent.subtasks.exists():
        return

    # Only auto-promote if a subtask is actually being worked on
    has_active_work = parent.subtasks.filter(
        status__in=[
            TaskStatusChoices.IN_PROGRESS,
            TaskStatusChoices.BLOCKED,
            TaskStatusChoices.PAUSED,
            TaskStatusChoices.SUBMITTED,
            TaskStatusChoices.REVIEW,
            TaskStatusChoices.REVISIONS_REQUIRED,
        ]
    ).exists()

    target_status = None
    for statuses, mapped_status in SUBTASKS_PARENT_TASK_ALL_MATCH_MAP.items():
        if not parent.subtasks.exclude(status__in=statuses).exists():
            target_status = mapped_status
            break

    if not target_status:
        for statuses, mapped_status in SUBTASKS_PARENT_TASK_SYNC_MAP.items():
            if parent.subtasks.filter(status__in=statuses).exists():
                target_status = mapped_status
                break

    if (
        parent.status == TaskStatusChoices.AWAITING_APPROVAL
        and not has_active_work
        and target_status
        not in {TaskStatusChoices.COMPLETED, TaskStatusChoices.CANCELLED}
    ):
        return

    if not target_status or target_status == parent.status:
        return

    if target_status == TaskStatusChoices.COMPLETED:
        try:
            parent._ensure_dependent_task_reached_the_dependent_status()
        except ValidationError:
            return

    timestamp_field = f"{target_status}_at"
    update_fields = ["status"]
    if hasattr(parent, timestamp_field) and not getattr(parent, timestamp_field):
        setattr(parent, timestamp_field, timezone.now())
        update_fields.append(timestamp_field)
    parent.status = target_status
    parent.save(update_fields=update_fields)


@receiver(pre_save, sender=Task)
def validate_parent_status_sync(sender, instance: Task, *args, **kwargs):
    if not instance.parent_id or instance.parent_version_id:
        return

    parent = instance.parent
    if not parent or parent.status in {
        TaskStatusChoices.CANCELLED,
        TaskStatusChoices.ARCHIVED,
    }:
        return

    other_subtasks = parent.subtasks.exclude(pk=instance.pk)
    target_status = None
    for statuses, mapped_status in SUBTASKS_PARENT_TASK_ALL_MATCH_MAP.items():
        if (
            instance.status in statuses
            and not other_subtasks.exclude(status__in=statuses).exists()
        ):
            target_status = mapped_status
            break

    if target_status == TaskStatusChoices.COMPLETED:
        parent._ensure_dependent_task_reached_the_dependent_status()


def notify_on_status_change(instance):
    messages = {
        ProjectStatusChoices.PENDING: {
            # UserRoleChoices.PROJECT_MANAGER: f"New request added for {instance.name}. Please review.",
        },
        ProjectStatusChoices.APPROVED_BY_OWNER: {
            UserRoleChoices.PROJECT_MANAGER: f"A new project ({instance.name}) is available.",
            UserRoleChoices.CLIENT: f"Your request for project {instance.name} is approved by the owner.",
        },
        ProjectStatusChoices.REVIEW: {
            UserRoleChoices.CLIENT: f"Please review your request for {instance.name}.",
        },
        ProjectStatusChoices.COMPLETED: {
            UserRoleChoices.PROJECT_MANAGER: f"{instance.name} is marked as completed",
        },
    }
    if role_messages := messages.get(instance.status, {}):
        for role, message in role_messages.items():
            notification = Notification.objects.create(
                title=f"Status Update for {instance.code}",
                message=message,
                content_object=instance,
                notification_type=NotificationTypeChoices.PROJECT_STATUS_UPDATED,
            )
            if role == UserRoleChoices.CLIENT:
                user = instance.client
                notification.recipients.set([user])
            else:
                users = User.objects.filter(role=role)
                notification.recipients.set(users)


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
def trigger_product_order_on_approval(sender, instance: Project, created, *args, **kwargs):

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
            print(f"⚠️ Failed to queue product order generation for {instance.code}: {e}")


@receiver(signal=post_save, sender=Task)
def add_task_status_tracking(sender, instance: Task, created, *args, **kwargs):
    if (
        created
        or instance._old_status != instance.status
        or instance._old_assignee != instance.assignee
        or instance._old_due_at != instance.due_at
    ):
        task_tracking = TaskStatusTracking(
            task=instance,
            old_status=instance._old_status or "",
            new_status=instance.status,
            old_assignee=instance._old_assignee,
            new_assignee=instance.assignee,
            old_due_at=instance._old_due_at,
            new_due_at=instance.due_at,
        )
        task_tracking.save()


@receiver(post_save, sender=Task)
def sync_parent_task_status(sender, instance: Task, created: bool, **kwargs):
    if not instance.parent_id or instance.parent_version_id:
        return

    parent = instance.parent
    if not parent:
        return

    _sync_parent_status_from_subtasks(parent)


@receiver(post_save, sender=Project)
def notify_on_project_update(sender, instance: Project, created, **kwargs):
    if created:
        """
        if created, send a notification to the business owner and client.
        """
        messages = {
            UserRoleChoices.OWNER: (
                Template("New Project Request"),
                Template("{{project.client.name}} has added a project request."),
            ),
            UserRoleChoices.CLIENT: (
                Template("Request Added Successfully"),
                Template("Your request for {{project.name}} has been added."),
            ),
        }
        Notification.add_notification(
            title=messages[UserRoleChoices.OWNER][0].render(
                Context({"project": instance})
            ),
            message=messages[UserRoleChoices.OWNER][1].render(
                Context({"project": instance})
            ),
            notification_type=NotificationTypeChoices.PROJECT_CREATED,
            content_object=instance,
            recipients=User.objects.filter(role=UserRoleChoices.OWNER),
        )
        Notification.add_notification(
            title=messages[UserRoleChoices.CLIENT][0].render(
                Context({"project": instance})
            ),
            message=messages[UserRoleChoices.CLIENT][1].render(
                Context({"project": instance})
            ),
            notification_type=NotificationTypeChoices.PROJECT_CREATED,
            content_object=instance,
            recipients=[instance.client] if instance.client else None,
        )
    else:
        if instance.has_status_changed:
            notify_on_status_change(instance)


@receiver(post_save, sender=Task)
def notify_on_task_update(sender, instance: Task, created: bool, **kwargs):
    if instance.assignee and (instance._old_assignee != instance.assignee):
        Notification.add_notification_for_type(
            notification_type=NotificationTypeChoices.TASK_ASSIGNED,
            content_object=instance,
            recipients=[instance.assignee],
            context=Context({"name": instance.assignee.name}),
        )
