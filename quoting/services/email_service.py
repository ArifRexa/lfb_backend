import html
import logging

from django.conf import settings
from django.core.mail import EmailMultiAlternatives

from app.tasks import send_gmail_emails
from app.utils.crypto import decrypt_text
from quoting.constants import (
    PROPOSAL_WITH_QUOTE_CC_EMAILS,
    PROPOSAL_WITHOUT_QUOTE_CC_EMAILS,
)
from quoting.models import Proposal

logger = logging.getLogger(__name__)


def _proposal_password_notice_html(plain_password: str) -> str:
    escaped = html.escape(plain_password, quote=True)
    return (
        '<div style="font-family: sans-serif; font-size: 14px; padding: 12px 16px; '
        "margin-bottom: 20px; background-color: #f4f4f5; border: 1px solid #e4e4e7; "
        'border-radius: 6px;">'
        '<p style="margin: 0 0 8px 0;"><strong>Proposal access</strong></p>'
        '<p style="margin: 0;">Use this password to view, approve, reject the proposal: '
        f"<strong>{escaped}</strong></p>"
        "</div>"
    )


def _proposal_cc_emails(proposal: Proposal) -> list[str]:
    if proposal.quote_id is not None:
        return list(PROPOSAL_WITH_QUOTE_CC_EMAILS)
    return list(PROPOSAL_WITHOUT_QUOTE_CC_EMAILS)


def send_proposal_email(proposal: Proposal) -> None:
    if proposal.quote_id is not None:
        quote_label = proposal.quote.code or f"Quote #{proposal.quote_id}"
    else:
        quote_label = proposal.display_title
    subject = f"Proposal for {quote_label}"

    plain_body = "Please view this proposal in an HTML-capable email client."
    html_body = proposal.html_design

    if proposal.is_password_protected and proposal.password_encrypted:
        try:
            plain_password = decrypt_text(proposal.password_encrypted.encode())
            plain_body = (
                "Your proposal access password:\n\n"
                f"{plain_password}\n\n"
                "Please view the full proposal in an HTML-capable email client."
            )
            prefix = _proposal_password_notice_html(plain_password)
            html_body = prefix + proposal.html_design
        except Exception as exc:
            logger.warning(
                "Could not decrypt proposal password for email (proposal_id=%s): %s",
                proposal.pk,
                exc,
            )

    email = EmailMultiAlternatives(
        subject=subject,
        body=plain_body,
        from_email=settings.DEFAULT_FROM_EMAIL,
        to=[proposal.client_email],
        cc=_proposal_cc_emails(proposal),
    )
    email.attach_alternative(html_body, "text/html")
    # Bypass GmailBackend.send_messages() async queue. send in-process so the
    # proposal task only complete after the Gmail API run and we can log any exceptions.
    send_gmail_emails([email])


def _resolve_pm_display_name(proposal: Proposal) -> str:
    """Project manager name for client confirmation — Jana, else project lead / prepared_by."""
    from rest_framework.exceptions import ValidationError

    from user.constants import UserRoleChoices
    from user.lookups import get_jana_user
    from user.models import User

    try:
        jana = get_jana_user()
        if jana:
            return jana.name or "Jana"
    except ValidationError:
        pass

    quote = proposal.quote if proposal.quote_id else None
    if quote and quote.project_id:
        lead = quote.project.assignees.filter(is_active=True).first()
        if lead:
            return lead.name or lead.email
    if quote and quote.prepared_by_id:
        return quote.prepared_by.name or quote.prepared_by.email

    lead = User.objects.filter(
        role=UserRoleChoices.PRODUCTION_LEAD, is_active=True
    ).first()
    if lead:
        return lead.name or "Jana"
    return "Jana"


def send_proposal_approval_confirmation_email(proposal: Proposal) -> None:
    to_email = (proposal.client_email or "").strip()
    if not to_email and proposal.quote_id and proposal.quote.client_id:
        to_email = (proposal.quote.client.email or "").strip()
    if not to_email and proposal.client_id:
        to_email = (proposal.client.email or "").strip()
    if not to_email:
        logger.warning(
            "No client email for approval confirmation (proposal_id=%s)",
            proposal.pk,
        )
        return

    pm_name = _resolve_pm_display_name(proposal)
    title = proposal.display_title
    subject = f'Thanks for approving "{title}"'
    plain_body = (
        f'Thanks for approving "{title}". We\'re excited to get started. '
        f"{pm_name} is your project manager and will be in touch shortly with next steps."
    )

    email = EmailMultiAlternatives(
        subject=subject,
        body=plain_body,
        from_email=settings.DEFAULT_FROM_EMAIL,
        to=[to_email],
    )
    send_gmail_emails([email])
