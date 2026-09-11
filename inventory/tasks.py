import logging

from celery import shared_task

logger = logging.getLogger(__name__)


"""
Celery tasks for inventory management.

ADD TO: inventory/tasks.py (append to existing file)

CELERY BEAT CONFIG — add to app/settings.py CELERY_BEAT_SCHEDULE:
    "check-stock-levels": {
        "task": "inventory.tasks.check_stock_levels_task",
        "schedule": crontab(hour=7, minute=0),  # Run daily at 7 AM
    },
    "expire-old-quotes": {
        "task": "quoting.tasks.expire_old_quotes",
        "schedule": crontab(hour=0, minute=0),  # Run at midnight
    },
"""


@shared_task(name="inventory.tasks.check_stock_levels_task")
def check_stock_levels_task():
    """
    Daily stock level check.

    Runs via Celery beat at 7 AM daily.
    Checks all products with alert thresholds and creates
    restock tasks/notifications for anything below threshold.
    """
    from inventory.services.reorder import ReorderService

    service = ReorderService()

    # Find all low-stock products
    alerts = service.check_all_stock_levels()
    logger.info(f"Stock level check found {len(alerts)} products below threshold")

    if alerts:
        created = service.create_restock_alerts(alerts)
        logger.info(f"Created {created} new restock alerts")

    return {
        "products_checked": "all",
        "alerts_found": len(alerts),
        "alerts_created": created if alerts else 0,
    }


@shared_task(name="inventory.tasks.generate_store_reorder_email_task")
def generate_store_reorder_email_task(client_user_id: int):
    """
    Generate reorder recommendation email for a specific store/client.

    Called on-demand or via scheduled job for Hattie B's stores.
    """
    from inventory.services.reorder import ReorderService
    from user.models import User

    try:
        client_user = User.objects.get(pk=client_user_id)
    except User.DoesNotExist:
        logger.error(f"Client user {client_user_id} not found")
        return

    service = ReorderService()
    email_data = service.generate_store_reorder_email(client_user)

    logger.info(
        f"Generated reorder email for {email_data['client']}: "
        f"{email_data['items_needing_reorder']} items need reorder"
    )

    # TODO: Wire to email sending (integration.services.gmail or notification)
    return email_data
