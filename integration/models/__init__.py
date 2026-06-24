"""
Integration app models.
"""

from .slack import SlackAccount, SlackChannel, SlackMessage, ProjectSlackChannel
from .gmail import (
    ProcessingStatus,
    GmailAccount,
    GmailEmail,
    BillingEmail,
    ServiceAccountConfig,
    EmailThread,
    SenderClientMapping,
    SenderProjectMapping,
)
from .fireflies import FirefliesMeeting
from .fireflies_config import FirefliesUserConfig, ParticipantAlias
from .toast import ToastSalesEmail, ToastItemMapping, DemandSignal
from .extraction_feedback import ExtractionFeedback

__all__ = [
    # Slack
    "SlackAccount",
    "SlackChannel",
    "SlackMessage",
    "ProjectSlackChannel",
    # Gmail
    "ProcessingStatus",
    "GmailAccount",
    "GmailEmail",
    "BillingEmail",
    # Service Account + Threading
    "ServiceAccountConfig",
    "EmailThread",
    "SenderClientMapping",
    "SenderProjectMapping",
    # Fireflies
    "FirefliesMeeting",
    "FirefliesUserConfig",
    "ParticipantAlias",
    # Toast
    "ToastSalesEmail",
    "ToastItemMapping",
    "DemandSignal",
    # Learning
    "ExtractionFeedback",
]
