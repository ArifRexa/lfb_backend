"""
Gmail OAuth service for handling OAuth2 authorization flow.
Manages authorization URL generation, token exchange, token refresh, and account management.
"""
import httpx
from typing import Dict, Any, Optional
from urllib.parse import urlencode
from django.conf import settings
from django.db import transaction
from django.utils import timezone
from datetime import timedelta
import logging
from asgiref.sync import sync_to_async

from integration.models import GmailAccount
from integration.utils.encryption import encrypt_token, decrypt_token

logger = logging.getLogger(__name__)


class GmailOAuthService:
    """
    Service for handling Gmail OAuth 2.0 flow.
    Provides methods for authorization, token exchange, refresh, and account management.
    """

    # Gmail/Google OAuth endpoints
    OAUTH_AUTHORIZE_URL = "https://accounts.google.com/o/oauth2/v2/auth"
    OAUTH_TOKEN_URL = "https://oauth2.googleapis.com/token"
    OAUTH_REVOKE_URL = "https://oauth2.googleapis.com/revoke"
    USERINFO_URL = "https://www.googleapis.com/oauth2/v2/userinfo"

    # Required OAuth scopes
    SCOPES = [
        "https://www.googleapis.com/auth/gmail.readonly",  # Read emails
        "https://www.googleapis.com/auth/gmail.modify",    # Modify labels (mark as read, etc.)
        "https://www.googleapis.com/auth/userinfo.email",  # Get user email address
    ]

    @staticmethod
    def get_authorization_url(state: Optional[str] = None) -> str:
        """
        Generate Gmail OAuth authorization URL.

        Args:
            state: Optional state parameter to pass to callback (e.g., JWT with user_id and project_id)

        Returns:
            Complete OAuth authorization URL
        """
        params = {
            "client_id": settings.GMAIL_CLIENT_ID,
            "redirect_uri": settings.GMAIL_REDIRECT_URI,
            "response_type": "code",
            "scope": " ".join(GmailOAuthService.SCOPES),  # Space-separated scopes
            "access_type": "offline",  # Request refresh token
            "prompt": "consent",  # Force consent screen to get refresh token
        }

        if state:
            params["state"] = state

        url = f"{GmailOAuthService.OAUTH_AUTHORIZE_URL}?{urlencode(params)}"
        logger.info(f"Generated Gmail OAuth URL with state: {state}")
        return url

    @staticmethod
    async def exchange_code_for_token(code: str) -> Dict[str, Any]:
        """
        Exchange OAuth authorization code for access and refresh tokens.

        Args:
            code: Authorization code from OAuth callback

        Returns:
            OAuth response data containing access token, refresh token, and expiry

        Raises:
            Exception: If token exchange fails
        """
        async with httpx.AsyncClient() as client:
            response = await client.post(
                GmailOAuthService.OAUTH_TOKEN_URL,
                data={
                    "client_id": settings.GMAIL_CLIENT_ID,
                    "client_secret": settings.GMAIL_CLIENT_SECRET,
                    "code": code,
                    "redirect_uri": settings.GMAIL_REDIRECT_URI,
                    "grant_type": "authorization_code",
                },
                timeout=30.0,
            )
            response.raise_for_status()
            data = response.json()

            if "error" in data:
                error = data.get("error", "Unknown error")
                error_description = data.get("error_description", "")
                logger.error(f"Gmail OAuth token exchange failed: {error} - {error_description}")
                raise Exception(f"Gmail OAuth failed: {error}")

            # Get user email address
            if "access_token" in data:
                user_info = await GmailOAuthService.get_user_info(data["access_token"])
                data["email"] = user_info.get("email")

            logger.info(f"Successfully exchanged code for token. Email: {data.get('email')}")
            return data

    @staticmethod
    async def refresh_access_token(gmail_account: GmailAccount) -> Dict[str, Any]:
        """
        Refresh an expired access token using the refresh token.

        Args:
            gmail_account: GmailAccount instance with refresh token

        Returns:
            New token data with access token and expiry

        Raises:
            Exception: If token refresh fails
        """
        refresh_token = decrypt_token(gmail_account.refresh_token)

        async with httpx.AsyncClient() as client:
            response = await client.post(
                GmailOAuthService.OAUTH_TOKEN_URL,
                data={
                    "client_id": settings.GMAIL_CLIENT_ID,
                    "client_secret": settings.GMAIL_CLIENT_SECRET,
                    "refresh_token": refresh_token,
                    "grant_type": "refresh_token",
                },
                timeout=30.0,
            )
            response.raise_for_status()
            data = response.json()

            if "error" in data:
                error = data.get("error", "Unknown error")
                logger.error(f"Gmail token refresh failed: {error}")
                raise Exception(f"Token refresh failed: {error}")

            logger.info(f"Successfully refreshed token for {gmail_account.email_address}")
            return data

    @staticmethod
    async def get_user_info(access_token: str) -> Dict[str, Any]:
        """
        Get user info (email address) from Gmail API.

        Args:
            access_token: Gmail API access token

        Returns:
            User info dictionary with email address

        Raises:
            Exception: If user info fetch fails
        """
        async with httpx.AsyncClient() as client:
            response = await client.get(
                GmailOAuthService.USERINFO_URL,
                headers={"Authorization": f"Bearer {access_token}"},
                timeout=30.0,
            )
            response.raise_for_status()
            data = response.json()

            logger.info(f"Fetched user info: {data.get('email')}")
            return data

    @staticmethod
    @transaction.atomic
    def save_gmail_account(user, oauth_data: Dict[str, Any]) -> GmailAccount:
        """
        Save or update Gmail account in database.

        Args:
            user: Django User instance
            oauth_data: OAuth response data from Gmail

        Returns:
            Created or updated GmailAccount instance
        """
        access_token = oauth_data.get("access_token")
        refresh_token = oauth_data.get("refresh_token")
        expires_in = oauth_data.get("expires_in", 3600)  # Default 1 hour
        email_address = oauth_data.get("email")

        if not email_address:
            raise ValueError("Email address not found in OAuth data")

        # Encrypt tokens before storing
        encrypted_access_token = encrypt_token(access_token)
        encrypted_refresh_token = encrypt_token(refresh_token) if refresh_token else None

        # Calculate token expiry
        token_expiry = timezone.now() + timedelta(seconds=expires_in)

        # Check if account already exists for this user and email
        # For existing accounts, preserve refresh token if new one not provided
        defaults_dict = {
            "access_token": encrypted_access_token,
            "token_type": oauth_data.get("token_type", "Bearer"),
            "token_expiry": token_expiry,
        }

        if encrypted_refresh_token:
            defaults_dict["refresh_token"] = encrypted_refresh_token

        account, created = GmailAccount.objects.update_or_create(
            user=user,
            email_address=email_address,
            defaults=defaults_dict
        )

        action = "Created" if created else "Updated"
        logger.info(f"{action} Gmail account for: {email_address} (user: {user.email})")
        return account

    @staticmethod
    @transaction.atomic
    def update_tokens(gmail_account: GmailAccount, token_data: Dict[str, Any]):
        """
        Update access token and expiry for an existing account.

        Args:
            gmail_account: GmailAccount instance to update
            token_data: New token data from refresh
        """
        access_token = token_data.get("access_token")
        expires_in = token_data.get("expires_in", 3600)

        # Encrypt new access token
        encrypted_access_token = encrypt_token(access_token)

        # Calculate new expiry
        token_expiry = timezone.now() + timedelta(seconds=expires_in)

        # Update account
        gmail_account.access_token = encrypted_access_token
        gmail_account.token_expiry = token_expiry
        gmail_account.save(update_fields=['access_token', 'token_expiry'])

        logger.info(f"Updated tokens for {gmail_account.email_address}")

    @staticmethod
    def is_token_expired(gmail_account: GmailAccount) -> bool:
        """
        Check if access token is expired or about to expire (within 5 minutes).

        Args:
            gmail_account: GmailAccount instance

        Returns:
            True if token is expired or about to expire
        """
        if not gmail_account.token_expiry:
            return True

        # Consider token expired if it expires within next 5 minutes
        expiry_threshold = timezone.now() + timedelta(minutes=5)
        is_expired = gmail_account.token_expiry <= expiry_threshold

        if is_expired:
            logger.info(f"Token for {gmail_account.email_address} is expired or about to expire")

        return is_expired

    @staticmethod
    async def get_valid_access_token(gmail_account: GmailAccount) -> str:
        """
        Get a valid (non-expired) access token, refreshing if necessary.

        Args:
            gmail_account: GmailAccount instance

        Returns:
            Valid decrypted access token

        Raises:
            Exception: If token refresh fails
        """
        # Check if token is expired
        if GmailOAuthService.is_token_expired(gmail_account):
            logger.info(f"Refreshing expired token for {gmail_account.email_address}")

            # Refresh token
            token_data = await GmailOAuthService.refresh_access_token(gmail_account)

            # Update account with new token (use sync_to_async for DB operations)
            await sync_to_async(GmailOAuthService.update_tokens)(gmail_account, token_data)

            # Reload from DB to get updated token (use sync_to_async)
            await sync_to_async(gmail_account.refresh_from_db)()

        # Return decrypted access token
        return decrypt_token(gmail_account.access_token)

    @staticmethod
    async def revoke_access(gmail_account: GmailAccount):
        """
        Revoke OAuth access for a Gmail account.

        Args:
            gmail_account: GmailAccount instance to revoke

        Raises:
            Exception: If revocation fails
        """
        try:
            access_token = decrypt_token(gmail_account.access_token)

            async with httpx.AsyncClient() as client:
                response = await client.post(
                    GmailOAuthService.OAUTH_REVOKE_URL,
                    params={"token": access_token},
                    timeout=30.0,
                )
                response.raise_for_status()

            logger.info(f"Successfully revoked access for {gmail_account.email_address}")

        except Exception as e:
            logger.error(f"Failed to revoke access for {gmail_account.email_address}: {e}")
            # Don't raise - we'll soft delete anyway

    @staticmethod
    def get_scopes_display() -> str:
        """
        Get human-readable description of OAuth scopes.

        Returns:
            Formatted string describing what access is requested
        """
        return """
This app will request the following permissions:
- Read your emails (gmail.readonly)
- Modify email labels like read/unread (gmail.modify)
- Access your email address (userinfo.email)

We use these permissions to:
1. Fetch emails from specific senders
2. Analyze email content to create/update project tasks
3. Mark processed emails as read (optional)
"""
