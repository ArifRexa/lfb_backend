import html
import logging

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.core.mail import EmailMultiAlternatives, get_connection

from app.utils.crypto import decrypt_text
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


def send_proposal_email(proposal: Proposal) -> None:
    host_user = settings.PROPOSAL_EMAIL_HOST_USER
    host_password = settings.PROPOSAL_EMAIL_HOST_PASSWORD
    from_email = settings.PROPOSAL_DEFAULT_FROM_EMAIL or host_user

    if not host_user or not host_password:
        raise ImproperlyConfigured(
            "Set PROPOSAL_EMAIL_HOST_USER and PROPOSAL_EMAIL_HOST_PASSWORD in .env "
        )
    if not from_email:
        raise ImproperlyConfigured(
            "Set PROPOSAL_DEFAULT_FROM_EMAIL or PROPOSAL_EMAIL_HOST_USER in .env."
        )
    if from_email != host_user:
        raise ImproperlyConfigured(
            "PROPOSAL_DEFAULT_FROM_EMAIL must match PROPOSAL_EMAIL_HOST_USER for Gmail SMTP."
        )

    quote_label = proposal.quote.code or f"Quote #{proposal.quote_id}"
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
        from_email=from_email,
        to=[proposal.client_email],
        connection=get_connection(
            backend=settings.PROPOSAL_EMAIL_BACKEND,
            host=settings.PROPOSAL_EMAIL_HOST,
            port=settings.PROPOSAL_EMAIL_PORT,
            username=host_user,
            password=host_password,
            use_tls=settings.PROPOSAL_EMAIL_USE_TLS,
            use_ssl=settings.PROPOSAL_EMAIL_USE_SSL,
        ),
    )
    email.attach_alternative(html_body, "text/html")
    email.send(fail_silently=False)