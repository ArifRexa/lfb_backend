"""
Quoting celery tasks.

ADD TO: quoting/tasks.py
"""

import logging
from celery import shared_task
from django.utils import timezone
from quoting.services.email_service import send_proposal_email

logger = logging.getLogger(__name__)

PROPOSAL_EMAIL_MAX_RETRIES = 3
PROPOSAL_EMAIL_RETRY_DELAY_SECONDS = 15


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
        ).update(
            status=ProposalStatusChoices.EXPIRED,
            expired_at=now,
        )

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
        status=ProposalStatusChoices.EXPIRED,
        expired_at=now,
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


@shared_task(
    name="quoting.tasks.send_proposal_email",
    bind=True,
    max_retries=PROPOSAL_EMAIL_MAX_RETRIES,
    default_retry_delay=PROPOSAL_EMAIL_RETRY_DELAY_SECONDS,
)
def send_proposal_email_task(self, proposal_id: int):
    from quoting.models import Proposal, ProposalStatusChoices

    try:
        proposal = Proposal.objects.select_related("quote").get(pk=proposal_id)
    except Proposal.DoesNotExist:
        logger.error("Proposal %s not found for email task", proposal_id)
        return {"success": False, "error": "proposal_not_found"}

    if proposal.status != ProposalStatusChoices.SENDING:
        logger.warning(
            "Skipping proposal email for %s: status is '%s', expected 'sending'",
            proposal_id,
            proposal.status,
        )
        return {"success": False, "error": "invalid_status", "status": proposal.status}

    try:
        send_proposal_email(proposal)
    except Exception as exc:
        attempt = self.request.retries + 1
        max_attempts = self.max_retries + 1
        logger.warning(
            "Proposal email failed (proposal_id=%s, attempt=%s/%s): %s",
            proposal_id,
            attempt,
            max_attempts,
            exc,
        )
        if self.request.retries >= self.max_retries:
            proposal.mark_failed(str(exc))
            proposal.save(update_fields=["status", "send_error", "failed_at", "updated_at"])
            logger.error(
                "Proposal %s marked failed after %s email attempts: %s",
                proposal_id,
                max_attempts,
                exc,
            )
            return {"success": False, "error": str(exc)}
        raise self.retry(exc=exc)

    proposal.mark_sent()
    proposal.save(
        update_fields=["status", "sent_at", "send_error", "expiry_date", "updated_at"]
    )
    logger.info("Proposal %s email sent successfully", proposal_id)
    return {"success": True, "proposal_id": proposal_id}
