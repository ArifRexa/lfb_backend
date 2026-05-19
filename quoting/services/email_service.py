from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.core.mail import EmailMultiAlternatives, get_connection

from quoting.models import Proposal


def send_proposal_email(proposal: Proposal) -> None:
    host_user = settings.PROPOSAL_EMAIL_HOST_USER
    host_password = settings.PROPOSAL_EMAIL_HOST_PASSWORD
    from_email = settings.PROPOSAL_DEFAULT_FROM_EMAIL or host_user

    if not host_user or not host_password:
        raise ImproperlyConfigured(
            "Set PROPOSAL_EMAIL_HOST_USER and PROPOSAL_EMAIL_HOST_PASSWORD in .env "
            "(Gmail App Password: https://myaccount.google.com/apppasswords)."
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

    email = EmailMultiAlternatives(
        subject=subject,
        body="Please view this proposal in an HTML-capable email client.",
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
    email.attach_alternative(proposal.html_design, "text/html")
    email.send(fail_silently=False)
