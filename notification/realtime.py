from django.db import transaction


def enqueue_realtime_delivery(recipient_ids: list[int]) -> None:
    """Schedule Channels fan-out after the current DB transaction commits."""
    ids = [rid for rid in recipient_ids if rid is not None]
    if not ids:
        return

    def _enqueue():
        from notification.tasks import deliver_realtime_notifications

        deliver_realtime_notifications.delay(ids)

    transaction.on_commit(_enqueue)
