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
)
from project.utils import extract_mentions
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


def notify_on_project_status_change(instance):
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
        actor_id = instance.updated_by_id
        for role, message in role_messages.items():
            if role == UserRoleChoices.CLIENT:
                if not instance.client_id or instance.client_id == actor_id:
                    continue
                recipients = [instance.client]
            else:
                recipients = User.objects.filter(role=role)
                if actor_id:
                    recipients = recipients.exclude(pk=actor_id)
                if not recipients.exists():
                    continue
            notification = Notification.objects.create(
                title=f"Status Update for {instance.code}",
                message=message,
                content_object=instance,
                notification_type=NotificationTypeChoices.PROJECT_STATUS_UPDATED,
            )
            notification.recipients.set(recipients)


@receiver(post_save, sender=Project)
def notify_on_project_update(sender, instance: Project, created, **kwargs):
    if created:
        """
        if created, send a notification to the business owner and client.
        """
        creator = instance.created_by

        if not creator or getattr(creator, "role", None) not in {
            UserRoleChoices.CLIENT,
            UserRoleChoices.COMPANY_ADMIN,
            UserRoleChoices.COMPANY_MANAGER,
        }:
            return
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
            recipients=User.objects.filter(role__in=[UserRoleChoices.OWNER, UserRoleChoices.PROJECT_MANAGER]),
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
            notify_on_project_status_change(instance)


@receiver(post_save, sender=Task)
def notify_on_task_update(sender, instance: Task, created: bool, **kwargs):
    try:
        if instance.assignee and (instance._old_assignee != instance.assignee):
            Notification.add_notification_for_type(
                notification_type=NotificationTypeChoices.TASK_ASSIGNED,
                content_object=instance,
                recipients=[instance.assignee],
                context=Context(
                    {"name": instance.assignee.name, "task_name": instance.name}
                ),
            )
        if instance.has_status_changed and not created:
            # if instance.status == TaskStatusChoices.SUBMITTED:
            # Notify leads when a task is submitted for review
            assignee_role = instance.assignee.role if instance.assignee else None
            recipient_q = Q(id=instance.assigned_by_id)
            if reporting_role := UserRoleChoices.get_reporting_role(role=assignee_role):
                recipient_q |= Q(role=reporting_role)
            recipients = User.objects.filter(recipient_q).distinct()
            Notification.add_notification_for_type(
                notification_type=NotificationTypeChoices.TASK_STATUS_UPDATED,
                content_object=instance,
                recipients=recipients,
                context=Context(
                    {
                        "task_name": instance.name,
                        "new_status": instance.status,
                    }
                ),
            )
    except Exception as e:
        logging.error(f"Error sending notification for task update: {e}")


@receiver(post_save, sender=TaskComment)
def notify_on_mention(sender, instance, created, **kwargs):
    """
    Create notifications when users are mentioned in comments.
    This signal triggers every time a TaskComment is saved.
    """
    if not created:
        return

    try:
        mentions = extract_mentions(instance.comment)
        if not mentions:
            return

        mentioned_user_ids = [mention["id"] for mention in mentions]
        mentioned_users = User.objects.filter(id__in=mentioned_user_ids)

        task = instance.task

        for user in mentioned_users:
            user_mention = next((m for m in mentions if m["id"] == user.id), None)
            if user_mention:
                title = f"You were mentioned in a comment on task: {task.name[:50]}{'...' if len(task.name) > 50 else ''}"
                message = f"{instance.created_by.name} mentioned you in a comment on task: {task.name}"

                notification = Notification.objects.create(
                    title=title,
                    message=message,
                    content_object=instance,  # Link to the comment that contains the mention
                    notification_type=NotificationTypeChoices.USER_MENTIONED,
                )
                notification.recipients.set([user])
    except Exception as e:
        pass


@receiver(post_save, sender=TaskComment)
def notify_to_asssignee_and_assigne_by_on_comment(sender, instance, created, **kwargs):

    if not created:
        return

    try:
        task = instance.task
        recipients = set()
        if task.assignee:
            recipients.add(task.assignee)
        if task.assigned_by:
            recipients.add(task.assigned_by)

        # Remove the comment creator from recipients to avoid self-notification
        if instance.created_by in recipients:
            recipients.remove(instance.created_by)

        if not recipients:
            return

        title = f"New comment on task: {task.name[:50]}{'...' if len(task.name) > 50 else ''}"
        message = f"{instance.created_by.name} commented on task: {task.name}"

        notification = Notification.objects.create(
            title=title,
            message=message,
            content_object=instance.task,  # Link to the task
            notification_type=NotificationTypeChoices.NEW_COMMENT,
        )
        notification.recipients.set(recipients)
    except Exception as e:
        pass
