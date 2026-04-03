"""
Integration services for third-party integrations.
"""

from .slack_oauth import SlackOAuthService
from .slack_message_fetcher import SlackMessageFetcherService
from .gmail_oauth import GmailOAuthService
from .gmail_message_fetcher import GmailMessageFetcherService
from .gmail_watch import GmailWatchService
from .gmail_attachment_service import GmailAttachmentService
from .gmail_service_account import (
    GmailServiceAccountService,
    get_access_token_for_auth_mode,
    get_access_token_for_auth_mode_async,
)
from .fireflies_service import FirefliesService

__all__ = [
    # Slack
    "SlackOAuthService",
    "SlackMessageFetcherService",
    # Gmail
    "GmailOAuthService",
    "GmailMessageFetcherService",
    "GmailWatchService",
    "GmailAttachmentService",
    "GmailServiceAccountService",
    "get_access_token_for_auth_mode",
    "get_access_token_for_auth_mode_async",
    # Fireflies
    "FirefliesService",
]
