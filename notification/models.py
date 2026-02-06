from typing import Iterable

from django.contrib.contenttypes.fields import GenericForeignKey
from django.contrib.contenttypes.models import ContentType
from django.db import models, transaction
from django.db.models import Model
from django.template import Context
from django.utils import timezone

from notification.constants import NotificationTypeChoices
from user.models import User


class Notification(models.Model):
    title = models.CharField(max_length=255)
    message = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    content_type = models.ForeignKey(
        ContentType, on_delete=models.CASCADE, null=True, blank=True
    )
    object_id = models.PositiveIntegerField(null=True, blank=True)
    content_object = GenericForeignKey("content_type", "object_id")

    recipients = models.ManyToManyField(
        to=User, through="NotificationRecipient", blank=True
    )
    notification_type = models.CharField(
        max_length=64,
        default="",
        blank=True,
        help_text="What type of notification is this?",
        choices=NotificationTypeChoices.choices,
    )

    def __str__(self):
        return self.title

    def mark_as_read(self, user):
        return self.notification_recipients.filter(user=user, read_at=None).update(
            read_at=timezone.now()
        )

    @classmethod
    def mark_all_as_read(cls, user):
        return NotificationRecipient.objects.filter(user=user).update(
            read_at=timezone.now()
        )

    @classmethod
    @transaction.atomic
    def add_notification(
        cls,
        title: str,
        recipients: Iterable[User] | None = None,
        message="",
        content_object: Model | None = None,
        notification_type: NotificationTypeChoices | None = None,
        *args,
        **kwargs,
    ):
        notification = cls.objects.create(
            title=title,
            message=message,
            content_object=content_object,
            notification_type=notification_type,
        )
        if recipients:
            notification.recipients.set(recipients)
        return notification

    @classmethod
    @transaction.atomic
    def add_notification_for_type(
        cls,
        notification_type: NotificationTypeChoices,
        context: Context,
        recipients,
        content_object: Model | None = None,
    ):
        title, message = NotificationTypeChoices.get_template_text(notification_type)

        if message:
            notification = cls.objects.create(
                title=title.render(context),
                content_object=content_object,
                message=message.render(context),
                notification_type=notification_type,
            )

            # Bulk create for performance
            notification_recipients = NotificationRecipient.objects.bulk_create(
                [
                    NotificationRecipient(notification=notification, user=recipient)
                    for recipient in recipients
                ]
            )

            # Manually trigger real-time notifications
            from .signals import send_realtime_notification

            for recipient in notification_recipients:
                send_realtime_notification(
                    sender=NotificationRecipient, instance=recipient, created=True, **{}
                )

            return notification


class NotificationRecipient(models.Model):
    """
    Each user who receives a notification gets their own record here.
    """

    notification = models.ForeignKey(
        Notification,
        on_delete=models.CASCADE,
        related_name="notification_recipients",
    )
    user = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
    )
    read_at = models.DateTimeField(null=True, blank=True)
    delivered_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ("notification", "user")
        ordering = ["-delivered_at"]

    def mark_as_read(self):
        if not self.read_at:
            self.read_at = timezone.now()
            self.save(update_fields=["read_at"])

    def __str__(self):
        return f"{self.user} → {self.notification.title}"
