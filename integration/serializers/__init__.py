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
    ProjectGmailSenderSerializer,
    GmailEmailListSerializer,
    GmailEmailDetailSerializer,
    ConnectSenderToProjectSerializer,
    GmailAccountWithAuthSerializer,
    EmailThreadListSerializer,
    EmailThreadDetailSerializer,
    LinkThreadSerializer,
    SenderClientMappingSerializer,
    SenderProjectMappingSerializer,
    CreateSenderMappingSerializer,
    ServiceAccountStatusSerializer,
)

__all__ = [
    # Slack
    'SlackAccountSerializer',
    'SlackChannelSerializer',
    'SlackChannelSelectionSerializer',
    'SlackMessageSerializer',
    'SlackMessageListSerializer',
    'ProjectSlackChannelSerializer',
    'ConnectChannelToProjectSerializer',
    'SlackAccountWithAuthSerializer',
    # Gmail
    'GmailAccountSerializer',
    'ProjectGmailSenderSerializer',
    'GmailEmailListSerializer',
    'GmailEmailDetailSerializer',
    'ConnectSenderToProjectSerializer',
    'GmailAccountWithAuthSerializer',
    # Email Threads
    'EmailThreadListSerializer',
    'EmailThreadDetailSerializer',
    'LinkThreadSerializer',
    # Sender Mappings
    'SenderClientMappingSerializer',
    'SenderProjectMappingSerializer',
    'CreateSenderMappingSerializer',
    # Service Account
    'ServiceAccountStatusSerializer',
]
