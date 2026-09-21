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
from .fireflies_participant_index import FirefliesParticipantIndexService
from .fireflies_meeting_persistence import save_meeting_from_parsed_data
from .fireflies_markdown_ingest import (
    MarkdownIngestError,
    parse_markdown_transcript,
)
from .fireflies_extraction import FirefliesExtractionService
from .fireflies_dedup import (
    find_duplicate_meeting,
    link_as_duplicate,
    resolve_canonical_or_self,
)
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
    "FirefliesParticipantIndexService",
    "save_meeting_from_parsed_data",
    "parse_markdown_transcript",
    "MarkdownIngestError",
    "FirefliesExtractionService",
    "find_duplicate_meeting",
    "link_as_duplicate",
    "resolve_canonical_or_self",
    "IntakeService",
    # Toast
    "ToastEmailParser",
    "process_toast_email",
]
