from django.contrib.auth import get_user_model

from user.constants import UserRoleChoices
from .models import Notification, NotificationRecipient

User = get_user_model()


def send_notification(
    title,
    message="",
    content_object=None,
    role: UserRoleChoices | None = None,
    users=None,
):
    """
    Create a Notification and deliver it to all matching users.

    - role: send to all users with this role
    - users: send to specific user queryset or list
    """
    notification = Notification.objects.create(
        title=title,
        message=message,
        content_object=content_object,
    )

    if role:
        role_users = User.objects.filter(role=role)
        _create_recipients(notification, role_users)
    if users:
        _create_recipients(notification, users)

    return notification


def _create_recipients(notification, users):
    recipients = [
        NotificationRecipient(notification=notification, user=user) for user in users
    ]
    NotificationRecipient.objects.bulk_create(recipients, ignore_conflicts=True)
