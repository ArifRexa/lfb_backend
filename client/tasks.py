from celery import shared_task


@shared_task(
    name="client.auto_reject_unapproved_restock_suggestions",
    bind=True,
    max_retries=2,
    default_retry_delay=300,
)
def auto_reject_unapproved_restock_suggestions_task(self):
    """Thursday 9 AM CT: reject restock suggestions not yet approved."""
    from client.services.restock_suggestion import (
        auto_reject_unapproved_restock_suggestions,
    )

    return auto_reject_unapproved_restock_suggestions()


@shared_task(
    name="client.send_restock_suggestions_without_action",
    bind=True,
    max_retries=2,
    default_retry_delay=300,
)
def send_restock_suggestions_without_action_task(self):
    """Wednesday 9 AM CT: remind stores that have not acted on this week's restock email."""
    from client.services.restock_suggestion import (
        send_restock_suggestions_without_action_emails,
    )

    return send_restock_suggestions_without_action_emails()
