"""
Quoting celery tasks.

ADD TO: quoting/tasks.py
"""

import logging
from celery import shared_task
from django.utils import timezone
from quoting.services.email_service import send_proposal_email

logger = logging.getLogger(__name__)


@shared_task(name="quoting.tasks.expire_old_quotes")
def expire_old_quotes():
    """
    Expire quotes past their expiry_date and mirror status on linked proposals.
    Also expire proposals past Proposal.expiry_date and sync linked quotes.
    Runs daily at midnight via Celery beat.
    """
    from quoting.models import (
        Proposal,
        ProposalStatusChoices,
        Quote,
        QuoteStatusChoices,
    )

    now = timezone.now()
    today = now.date()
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

    proposal_qs = Proposal.objects.filter(
        status__in=[
            ProposalStatusChoices.SENT,
            ProposalStatusChoices.REVISION,
        ],
        expiry_date__isnull=False,
        expiry_date__lt=now,
    )
    quote_ids_from_proposals = list(
        proposal_qs.values_list("quote_id", flat=True)
    )
    expired_proposal_direct = proposal_qs.update(
        status=ProposalStatusChoices.EXPIRED
    )
    expired_proposal_count += expired_proposal_direct

    extra_quote_expired = 0
    if quote_ids_from_proposals:
        extra_quote_expired = Quote.objects.filter(
            pk__in=quote_ids_from_proposals,
            status__in=[
                QuoteStatusChoices.SENT,
                QuoteStatusChoices.REVISION_REQUESTED,
            ],
        ).update(status=QuoteStatusChoices.EXPIRED)
    expired_quote_count += extra_quote_expired

    logger.info(
        "Expired %s quotes and %s proposals (quote-date + proposal-date paths)",
        expired_quote_count,
        expired_proposal_count,
    )
    return {
        "expired_quote_count": expired_quote_count,
        "expired_proposal_count": expired_proposal_count,
    }

@shared_task(name="quoting.tasks.send_proposal_email")
def send_proposal_email_task(proposal_id: int):
    from quoting.models import Proposal

    proposal = Proposal.objects.select_related("quote").get(pk=proposal_id)
    send_proposal_email(proposal)