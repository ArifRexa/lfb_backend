"""
Integration app models.
"""

from .slack import SlackAccount, SlackChannel, SlackMessage, ProjectSlackChannel
from .gmail import (
    GmailAccount,
    GmailEmail,
    BillingEmail,
    ServiceAccountConfig,
    EmailThread,
    SenderClientMapping,
    SenderProjectMapping,
)

__all__ = [
    # Slack
    "SlackAccount",
    "SlackChannel",
    "SlackMessage",
    "ProjectSlackChannel",
    # Gmail
    "GmailAccount",
    "GmailEmail",
    "BillingEmail",
    # Service Account + Threading
    "ServiceAccountConfig",
    "EmailThread",
    "SenderClientMapping",
    "SenderProjectMapping",
]
