from django.conf import settings
from django.core.mail import EmailMultiAlternatives

from quoting.models import Proposal


def send_proposal_email(proposal: Proposal) -> None:
    quote_label = proposal.quote.code or f"Quote #{proposal.quote_id}"
    subject = f"Proposal for {quote_label}"

    email = EmailMultiAlternatives(
        subject=subject,
        body="Please view this proposal in an HTML-capable email client.",
        from_email=settings.DEFAULT_FROM_EMAIL,
        to=[proposal.client_email],
    )
    email.attach_alternative(proposal.rendered_html, "text/html")
    email.send(fail_silently=False)
