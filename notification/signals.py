from django.db.models.signals import post_save
from django.dispatch import receiver

from .models import NotificationRecipient
from .realtime import enqueue_realtime_delivery


@receiver(post_save, sender=NotificationRecipient)
def send_realtime_notification(sender, instance, created, **kwargs):
    if not created:
        return

    enqueue_realtime_delivery([instance.pk])
