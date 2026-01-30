from django.db.models.signals import post_save
from django.dispatch import receiver
from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from .models import NotificationRecipient


@receiver(post_save, sender=NotificationRecipient)
def send_realtime_notification(sender, instance, created, **kwargs):
    if not created:
        return

    try:
        channel_layer = get_channel_layer()
        content_type = instance.notification.content_type
        data = {
            "id": instance.notification.id,
            "title": instance.notification.title,
            "message": instance.notification.message,
            "created_at": instance.notification.created_at.isoformat(),
            "read_at": instance.read_at.isoformat() if instance.read_at else None,
            "content_type": f"{content_type.app_label}.{content_type.model}"
            if content_type
            else None,
            "object_id": instance.notification.object_id,
            "notification_type": instance.notification.notification_type
            if instance.notification.notification_type
            else None,
        }

        async_to_sync(channel_layer.group_send)(
            f"user_{instance.user.id}",
            {"type": "notify", "data": data},
        )
    except Exception:
        pass
