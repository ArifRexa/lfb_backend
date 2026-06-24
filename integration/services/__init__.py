"""
Integration services for third-party integrations.
"""

from .slack_oauth import SlackOAuthService
from .slack_message_fetcher import SlackMessageFetcherService
from .gmail_oauth import GmailOAuthService
from .gmail_message_fetcher import GmailMessageFetcherService
from .gmail_watch import GmailWatchService
from .gmail_attachment_service import GmailAttachmentService
from .email_digest import EmailDigestService, DigestResult
from .gmail_service_account import (
    GmailServiceAccountService,
    get_access_token_for_auth_mode,
    get_access_token_for_auth_mode_async,
)
from .fireflies_service import FirefliesService
from .fireflies_meeting_service import FirefliesMeetingService
from .fireflies_participant_matching import FirefliesParticipantMatcher
from .fireflies_extraction import FirefliesExtractionService
from .intake_service import IntakeService
from .toast_email_parser import ToastEmailParser, process_toast_email

__all__ = [
    # Slack
    "SlackOAuthService",
    "SlackMessageFetcherService",
    # Gmail
    "GmailOAuthService",
    "GmailMessageFetcherService",
    "GmailWatchService",
    "GmailAttachmentService",
    "EmailDigestService",
    "DigestResult",
    "GmailServiceAccountService",
    "get_access_token_for_auth_mode",
    "get_access_token_for_auth_mode_async",
    # Fireflies
    "FirefliesService",
    "FirefliesMeetingService",
    "FirefliesParticipantMatcher",
    "FirefliesExtractionService",
    "IntakeService",
    # Toast
    "ToastEmailParser",
    "process_toast_email",
]
