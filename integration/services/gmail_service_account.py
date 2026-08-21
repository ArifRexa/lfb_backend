"""
Gmail Service Account service for domain-wide delegation authentication.
Uses a Google Workspace service account to access a central inbox.
"""
import json
import logging
from typing import Optional

from django.conf import settings
from google.oauth2 import service_account
from googleapiclient.discovery import build

from integration.models import ServiceAccountConfig

logger = logging.getLogger(__name__)

# Scopes required for Gmail read + modify
GMAIL_SCOPES = [
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.modify",
]


class GmailServiceAccountService:
    """
    Service for authenticating with Gmail API via Google Workspace service account
    with domain-wide delegation. Impersonates a delegated user to access their inbox.
    """

    @staticmethod
    def get_credentials(config: Optional[ServiceAccountConfig] = None):
        """
        Create service account credentials with domain-wide delegation.

        Args:
            config: ServiceAccountConfig instance. If None, loads from DB or settings.

        Returns:
            google.oauth2.service_account.Credentials
        """
        if config is None:
            config = GmailServiceAccountService._get_active_config()

        if config:
            # Load from DB config
            creds_info = json.loads(config.credentials_json)
            scopes = config.scopes or GMAIL_SCOPES
            delegated_user = config.delegated_user_email
        else:
            # Fallback to settings file
            sa_file = settings.GMAIL_SERVICE_ACCOUNT_FILE
            delegated_user = settings.GMAIL_DELEGATED_USER

            if not sa_file or not delegated_user:
                raise ValueError(
                    "No service account config found. "
                    "Set GMAIL_SERVICE_ACCOUNT_FILE and GMAIL_DELEGATED_USER in settings, "
                    "or create a ServiceAccountConfig in the admin."
                )

            with open(sa_file) as f:
                creds_info = json.load(f)
            scopes = GMAIL_SCOPES

        credentials = service_account.Credentials.from_service_account_info(
            creds_info,
            scopes=scopes,
        )
        # Impersonate the delegated user
        delegated_credentials = credentials.with_subject(delegated_user)

        logger.info(f"Created service account credentials for delegated user: {delegated_user}")
        return delegated_credentials

    @staticmethod
    def get_gmail_service(config: Optional[ServiceAccountConfig] = None):
        """
        Get an authenticated Gmail API service client.

        Args:
            config: ServiceAccountConfig instance. If None, auto-loads.

        Returns:
            googleapiclient.discovery.Resource (Gmail API service)
        """
        credentials = GmailServiceAccountService.get_credentials(config)
        service = build("gmail", "v1", credentials=credentials)
        logger.info("Built Gmail API service via service account")
        return service

    @staticmethod
    def get_access_token(config: Optional[ServiceAccountConfig] = None) -> str:
        """
        Get a valid access token from service account credentials.
        This is used by existing services that expect a raw access token (httpx calls).

        Args:
            config: ServiceAccountConfig instance.

        Returns:
            Valid access token string
        """
        import google.auth.transport.requests

        credentials = GmailServiceAccountService.get_credentials(config)

        # Refresh to get a valid token
        request = google.auth.transport.requests.Request()
        credentials.refresh(request)

        logger.info("Obtained access token from service account credentials")
        return credentials.token

    @staticmethod
    def _get_active_config() -> Optional[ServiceAccountConfig]:
        """Get the active ServiceAccountConfig from DB."""
        try:
            return ServiceAccountConfig.objects.filter(is_active=True).first()
        except Exception as e:
            logger.debug(f"Could not load ServiceAccountConfig from DB: {e}")
            return None

    @staticmethod
    def get_delegated_email(config: Optional[ServiceAccountConfig] = None) -> str:
        """Get the delegated user email (the inbox being monitored)."""
        if config is None:
            config = GmailServiceAccountService._get_active_config()

        if config:
            return config.delegated_user_email

        return settings.GMAIL_DELEGATED_USER

    @staticmethod
    def test_connection(config: Optional[ServiceAccountConfig] = None) -> dict:
        """
        Test service account connection by fetching the user's profile.

        Returns:
            dict with email, messagesTotal, threadsTotal on success
        """
        try:
            service = GmailServiceAccountService.get_gmail_service(config)
            profile = service.users().getProfile(userId="me").execute()
            logger.info(f"Service account connection test successful: {profile.get('emailAddress')}")
            return {
                "success": True,
                "email": profile.get("emailAddress"),
                "messages_total": profile.get("messagesTotal"),
                "threads_total": profile.get("threadsTotal"),
                "history_id": profile.get("historyId"),
            }
        except Exception as e:
            logger.error(f"Service account connection test failed: {e}")
            return {
                "success": False,
                "error": str(e),
            }


def get_access_token_for_auth_mode(gmail_account=None) -> str:
    """
    Get a valid access token based on GMAIL_AUTH_MODE setting.
    Abstracts over both OAuth and service account auth modes.

    Args:
        gmail_account: GmailAccount instance (required for OAuth mode)

    Returns:
        Valid access token string
    """
    import asyncio
    from asgiref.sync import async_to_sync

    auth_mode = getattr(settings, "GMAIL_AUTH_MODE", "service_account")

    if auth_mode == "service_account":
        return GmailServiceAccountService.get_access_token()
    else:
        # OAuth mode - requires gmail_account
        if gmail_account is None:
            raise ValueError("gmail_account is required for OAuth auth mode")

        from integration.services.gmail_oauth import GmailOAuthService

        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            token = loop.run_until_complete(
                GmailOAuthService.get_valid_access_token(gmail_account)
            )
        finally:
            loop.close()
        return token


async def get_access_token_for_auth_mode_async(gmail_account=None) -> str:
    """
    Async version of get_access_token_for_auth_mode.
    """
    auth_mode = getattr(settings, "GMAIL_AUTH_MODE", "service_account")

    if auth_mode == "service_account":
        # Service account token refresh is synchronous, wrap it
        from asgiref.sync import sync_to_async
        return await sync_to_async(
            GmailServiceAccountService.get_access_token, thread_sensitive=False
        )()
    else:
        if gmail_account is None:
            raise ValueError("gmail_account is required for OAuth auth mode")

        from integration.services.gmail_oauth import GmailOAuthService
        return await GmailOAuthService.get_valid_access_token(gmail_account)
