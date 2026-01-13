"""
Integration services for third-party integrations.
"""
from .slack_oauth import SlackOAuthService
from .slack_message_fetcher import SlackMessageFetcherService
from .gmail_oauth import GmailOAuthService
from .gmail_message_fetcher import GmailMessageFetcherService
from .gmail_watch import GmailWatchService
from .gmail_attachment_service import GmailAttachmentService

__all__ = [
    # Slack
    'SlackOAuthService',
    'SlackMessageFetcherService',
    # Gmail
    'GmailOAuthService',
    'GmailMessageFetcherService',
    'GmailWatchService',
    'GmailAttachmentService',
]
