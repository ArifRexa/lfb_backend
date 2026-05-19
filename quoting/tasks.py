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
    Expire quotes past their expiry_date and mirror status on linked proposals.
    Runs daily at midnight via Celery beat.
    """
    from quoting.models import (
        Proposal,
        ProposalStatusChoices,
        Quote,
        QuoteStatusChoices,
    )

    today = timezone.now().date()
    quotes_qs = Quote.objects.filter(
        status__in=[
            QuoteStatusChoices.SENT,
            QuoteStatusChoices.REVISION_REQUESTED,
        ],
        expiry_date__lt=today,
    )
    quote_ids = list(quotes_qs.values_list("pk", flat=True))
    expired_quote_count = quotes_qs.update(status=QuoteStatusChoices.EXPIRED)

    expired_proposal_count = 0
    if quote_ids:
        expired_proposal_count = Proposal.objects.filter(
            quote_id__in=quote_ids,
            status__in=[
                ProposalStatusChoices.SENT,
                ProposalStatusChoices.REVISION,
            ],
        ).update(status=ProposalStatusChoices.EXPIRED)

    logger.info(
        "Expired %s quotes and %s proposals past expiry date",
        expired_quote_count,
        expired_proposal_count,
    )
    return {
        "expired_quote_count": expired_quote_count,
        "expired_proposal_count": expired_proposal_count,
    }
