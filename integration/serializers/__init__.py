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
]
