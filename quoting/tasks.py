"""
Quoting celery tasks.

ADD TO: quoting/tasks.py
"""

import logging
from celery import shared_task
from django.utils import timezone

logger = logging.getLogger(__name__)


@shared_task(name="quoting.tasks.expire_old_quotes")
def expire_old_quotes():
    """
    Expire quotes past their expiry_date.
    Runs daily at midnight via Celery beat.
    """
    from quoting.models import Quote, QuoteStatusChoices

    expired = Quote.objects.filter(
        status=QuoteStatusChoices.SENT,
        expiry_date__lt=timezone.now().date(),
    ).update(status=QuoteStatusChoices.EXPIRED)

    logger.info(f"Expired {expired} quotes past their expiry date")
    return {"expired_count": expired}
