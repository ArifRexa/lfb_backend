"""
Integration app models.
"""

from django.db import models

from app.utils.mixins.models import ModelMixin

from .extraction_feedback import ExtractionFeedback
from .fireflies import FirefliesMeeting, MeetingAttachment
from .fireflies_config import FirefliesUserConfig, ParticipantAlias
from .fireflies_context import (
    FirefliesContextInitiationSource,
    FirefliesContextInjection,
    FirefliesContextInjectionStatus,
    FirefliesContextSuggestionDismissal,
    FirefliesMeetingIngestionSource,
    FirefliesMeetingParticipantIndex,
    MatchedEntityType,
    ParticipantMatchMethod,
)
from .gmail import (
    BillingEmail,
    EmailThread,
    GmailAccount,
    GmailEmail,
    ProcessingStatus,
    SenderClientMapping,
    SenderProjectMapping,
    ServiceAccountConfig,
)
from .slack import ProjectSlackChannel, SlackAccount, SlackChannel, SlackMessage
from .toast import DemandSignal, ToastItemMapping, ToastSalesEmail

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
    "MeetingAttachment",
    "FirefliesUserConfig",
    "ParticipantAlias",
    "FirefliesContextInjection",
    "FirefliesContextInjectionStatus",
    "FirefliesContextInitiationSource",
    "FirefliesContextSuggestionDismissal",
    "FirefliesMeetingIngestionSource",
    "FirefliesMeetingParticipantIndex",
    "MatchedEntityType",
    "ParticipantMatchMethod",
    # Toast
    "ToastSalesEmail",
    "ToastItemMapping",
    "DemandSignal",
    # Learning
    "ExtractionFeedback",
]


class WebhookRequestLog(ModelMixin):
    url = models.URLField()
    headers = models.JSONField(default=dict)
    data = models.JSONField(default=dict)
    error = models.TextField(blank=True, default="")
    has_succeed = models.BooleanField(null=True, blank=True)
