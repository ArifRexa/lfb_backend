"""
Integration serializers.
"""

from .slack import (
    SlackAccountSerializer,
    SlackChannelSerializer,
    SlackChannelSelectionSerializer,
    SlackMessageSerializer,
    SlackMessageListSerializer,
    ProjectSlackChannelSerializer,
    ConnectChannelToProjectSerializer,
    SlackAccountWithAuthSerializer,
)
from .gmail import (
    GmailAccountSerializer,
    GmailEmailListSerializer,
    GmailEmailDetailSerializer,
    GmailAccountWithAuthSerializer,
    EmailThreadListSerializer,
    EmailThreadDetailSerializer,
    LinkThreadSerializer,
    SenderClientMappingSerializer,
    SenderProjectMappingSerializer,
    CreateSenderMappingSerializer,
    ServiceAccountStatusSerializer,
)
from .fireflies import FirefliesMeetingSerializer, MeetingAttachmentSerializer

__all__ = [
    # Slack
    "SlackAccountSerializer",
    "SlackChannelSerializer",
    "SlackChannelSelectionSerializer",
    "SlackMessageSerializer",
    "SlackMessageListSerializer",
    "ProjectSlackChannelSerializer",
    "ConnectChannelToProjectSerializer",
    "SlackAccountWithAuthSerializer",
    # Gmail
    "GmailAccountSerializer",
    "GmailEmailListSerializer",
    "GmailEmailDetailSerializer",
    "GmailAccountWithAuthSerializer",
    # Email Threads
    "EmailThreadListSerializer",
    "EmailThreadDetailSerializer",
    "LinkThreadSerializer",
    # Sender Mappings
    "SenderClientMappingSerializer",
    "SenderProjectMappingSerializer",
    "CreateSenderMappingSerializer",
    # Service Account
    "ServiceAccountStatusSerializer",
    # Fireflies
    "FirefliesMeetingSerializer",
    "MeetingAttachmentSerializer",
]
