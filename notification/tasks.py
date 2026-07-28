import logging

from asgiref.sync import async_to_sync
from celery import shared_task
from channels.layers import get_channel_layer

logger = logging.getLogger(__name__)


def _build_notification_payload(recipient) -> dict:
    notification = recipient.notification
    content_type = notification.content_type
    return {
        "id": notification.id,
        "title": notification.title,
        "message": notification.message,
        "created_at": notification.created_at.isoformat(),
        "read_at": recipient.read_at.isoformat() if recipient.read_at else None,
        "content_type": (
            f"{content_type.app_label}.{content_type.model}" if content_type else None
        ),
        "object_id": notification.object_id,
        "notification_type": (
            notification.notification_type if notification.notification_type else None
        ),
    }


def _publish_to_user(user_id: int, data: dict) -> None:
    channel_layer = get_channel_layer()
    if channel_layer is None:
        raise RuntimeError("Channel layer is not configured")
    async_to_sync(channel_layer.group_send)(
        f"user_{user_id}",
        {"type": "notify", "data": data},
    )


@shared_task(
    name="notification.deliver_realtime_notifications",
    autoretry_for=(Exception,),
    retry_backoff=True,
    retry_kwargs={"max_retries": 3},
)
def deliver_realtime_notifications(recipient_ids: list[int]) -> dict:
    """
    Push WebSocket notifications for the given NotificationRecipient PKs.

    Runs after transaction.on_commit so clients never see a push before the
    recipient rows are visible in the database.
    """
    from notification.models import NotificationRecipient

    if not recipient_ids:
        return {"status": "skipped", "reason": "empty", "delivered": 0}

    recipients = (
        NotificationRecipient.objects.filter(pk__in=recipient_ids)
        .select_related(
            "notification",
            "notification__content_type",
            "user",
        )
    )
    found = {r.pk: r for r in recipients}
    delivered = 0

    for rid in recipient_ids:
        recipient = found.get(rid)
        if recipient is None:
            logger.info(
                "deliver_realtime_notifications: recipient %s gone, skipping",
                rid,
            )
            continue
        try:
            _publish_to_user(recipient.user.id, _build_notification_payload(recipient))
            delivered += 1
        except Exception:
            logger.exception(
                "deliver_realtime_notifications: failed for recipient %s",
                rid,
            )
            raise

    return {
        "status": "ok",
        "requested": len(recipient_ids),
        "delivered": delivered,
    }


@shared_task(name="notification.clear_old_notifications")
def clear_old_notifications() -> dict:
    """Delete notifications older than 45 days. Recipients cascade-delete."""
    from datetime import timedelta

    from django.utils import timezone

    from notification.models import Notification

    cutoff = timezone.now() - timedelta(days=45)
    deleted_count, _ = Notification.objects.filter(created_at__lt=cutoff).delete()
    logger.info(
        "clear_old_notifications: deleted %s rows older than %s",
        deleted_count,
        cutoff,
    )
    return {
        "status": "ok",
        "deleted": deleted_count,
        "cutoff": cutoff.isoformat(),
    }
