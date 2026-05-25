"""
Slack OAuth service for handling OAuth2 authorization flow.
Manages authorization URL generation, token exchange, and channel syncing.
"""
import httpx
from typing import Dict, Any, Optional, List
from urllib.parse import urlencode
from django.conf import settings
from django.db import transaction
import logging

from integration.models import SlackAccount, SlackChannel
from integration.utils.encryption import encrypt_token

logger = logging.getLogger(__name__)


class SlackOAuthService:
    """
    Service for handling Slack OAuth 2.0 flow.
    Provides methods for authorization, token exchange, and workspace setup.
    """

    # Slack API endpoints
    OAUTH_AUTHORIZE_URL = "https://slack.com/oauth/v2/authorize"
    OAUTH_ACCESS_URL = "https://slack.com/api/oauth.v2.access"
    CONVERSATIONS_LIST_URL = "https://slack.com/api/conversations.list"

    # Required OAuth scopes (Bot Token Scopes)
    SCOPES = [
        "channels:history",     # View messages in public channels
        "channels:join",        # Join public channels
        "channels:read",        # View basic info about public channels
        "chat:write",          # Send messages as @Super
        "chat:write.public",   # Send messages to channels @Super isn't a member of
        "groups:history",      # View messages in private channels
        "groups:read",         # View basic info about private channels
        "im:history",          # View messages in direct messages
        "im:read",             # View basic info about direct messages
        "im:write",            # Start direct messages with people
        "mpim:history",        # View messages in group direct messages
        "mpim:read",           # View basic info about group direct messages
        "team:read",           # View workspace name, email domain, and icon
        "users:read",          # View people in workspace
        "users:write",         # Set presence for @Super
    ]

    @staticmethod
    def get_authorization_url(state: Optional[str] = None) -> str:
        """
        Generate Slack OAuth authorization URL.

        Args:
            state: Optional state parameter to pass to callback (e.g., user_id)

        Returns:
            Complete OAuth authorization URL
        """
        params = {
            "client_id": settings.SLACK_CLIENT_ID,
            "redirect_uri": settings.SLACK_REDIRECT_URI,
            "scope": " ".join(SlackOAuthService.SCOPES),  # Space-separated scopes
        }

        if state:
            params["state"] = state

        url = f"{SlackOAuthService.OAUTH_AUTHORIZE_URL}?{urlencode(params)}"
        logger.info(f"Generated Slack OAuth URL with state: {state}")
        return url

    @staticmethod
    async def exchange_code_for_token(code: str) -> Dict[str, Any]:
        """
        Exchange OAuth authorization code for access token.

        Args:
            code: Authorization code from OAuth callback

        Returns:
            OAuth response data containing access token and workspace info

        Raises:
            Exception: If token exchange fails
        """
        async with httpx.AsyncClient() as client:
            response = await client.post(
                SlackOAuthService.OAUTH_ACCESS_URL,
                data={
                    "client_id": settings.SLACK_CLIENT_ID,
                    "client_secret": settings.SLACK_CLIENT_SECRET,
                    "code": code,
                    "redirect_uri": settings.SLACK_REDIRECT_URI,
                },
                timeout=30.0,
            )
            response.raise_for_status()
            data = response.json()

            if not data.get("ok"):
                error = data.get("error", "Unknown error")
                logger.error(f"Slack OAuth token exchange failed: {error}")
                raise Exception(f"Slack OAuth failed: {error}")

            workspace_name = data.get('team', {}).get('name', 'Unknown')
            logger.info(f"Successfully exchanged code for token. Workspace: {workspace_name}")
            return data

    @staticmethod
    @transaction.atomic
    def save_slack_account(user, oauth_data: Dict[str, Any]) -> SlackAccount:
        """
        Save or update Slack account in database.

        Args:
            user: Django User instance
            oauth_data: OAuth response data from Slack

        Returns:
            Created or updated SlackAccount instance
        """
        access_token = oauth_data.get("access_token")
        team = oauth_data.get("team", {})

        workspace_id = team.get("id")
        workspace_name = team.get("name")

        # Encrypt access token before storing
        encrypted_token = encrypt_token(access_token)

        # Check if account already exists for this user and workspace
        account, created = SlackAccount.objects.update_or_create(
            user=user,
            workspace_id=workspace_id,
            defaults={
                "workspace_name": workspace_name,
                "access_token": encrypted_token,
                "token_type": oauth_data.get("token_type", "Bearer"),
                "bot_user_id": oauth_data.get("bot_user_id"),
                "team_name": workspace_name,
            }
        )

        action = "Created" if created else "Updated"
        logger.info(f"{action} Slack account for workspace: {workspace_name} (user: {user.email})")
        return account

    @staticmethod
    async def fetch_channels(access_token: str) -> List[Dict[str, Any]]:
        """
        Fetch all channels from Slack workspace.

        Args:
            access_token: Decrypted Slack API access token

        Returns:
            List of channel data dictionaries

        Raises:
            Exception: If channel fetch fails
        """
        channels = []
        cursor = None

        async with httpx.AsyncClient() as client:
            while True:
                params = {
                    "types": "public_channel,private_channel",
                    "exclude_archived": "true",
                    "limit": 200,
                }
                if cursor:
                    params["cursor"] = cursor

                response = await client.get(
                    SlackOAuthService.CONVERSATIONS_LIST_URL,
                    headers={"Authorization": f"Bearer {access_token}"},
                    params=params,
                    timeout=30.0,
                )
                response.raise_for_status()
                data = response.json()

                if not data.get("ok"):
                    error = data.get("error", "Unknown error")
                    logger.error(f"Failed to fetch channels: {error}")
                    raise Exception(f"Failed to fetch channels: {error}")

                channels.extend(data.get("channels", []))

                # Handle pagination
                cursor = data.get("response_metadata", {}).get("next_cursor")
                if not cursor:
                    break

        logger.info(f"Fetched {len(channels)} channels from Slack")
        return channels

    @staticmethod
    @transaction.atomic
    def sync_channels(account: SlackAccount, channels_data: List[Dict[str, Any]]) -> List[SlackChannel]:
        """
        Sync channels from Slack to database.

        Args:
            account: SlackAccount instance
            channels_data: List of channel data from Slack API

        Returns:
            List of synced SlackChannel instances
        """
        synced_channels = []

        for channel_data in channels_data:
            channel_id = channel_data.get("id")
            channel_name = channel_data.get("name")
            is_private = channel_data.get("is_private", False)

            # Update or create channel
            channel, created = SlackChannel.objects.update_or_create(
                account=account,
                channel_id=channel_id,
                defaults={
                    "channel_name": channel_name,
                    "is_private": is_private,
                }
            )

            synced_channels.append(channel)

        logger.info(f"Synced {len(synced_channels)} channels for workspace: {account.workspace_name}")
        return synced_channels

    @staticmethod
    async def check_channel_access(access_token: str, channel_id: str) -> Dict[str, Any]:
        """
        Check if bot has access to read messages from a specific channel.
        Attempts to fetch the latest message to verify permissions.

        Args:
            access_token: Decrypted Slack API access token
            channel_id: Slack channel ID to check

        Returns:
            Dict with 'has_access' (bool) and 'error' (str if no access)
        """
        async with httpx.AsyncClient() as client:
            # Try to fetch channel history (just 1 message to test access)
            response = await client.get(
                "https://slack.com/api/conversations.history",
                headers={"Authorization": f"Bearer {access_token}"},
                params={
                    "channel": channel_id,
                    "limit": 1,
                },
                timeout=30.0,
            )
            response.raise_for_status()
            data = response.json()

            if data.get("ok"):
                logger.info(f"Bot has access to channel: {channel_id}")
                return {
                    "has_access": True,
                    "channel_info": data
                }
            else:
                error = data.get("error", "Unknown error")
                logger.warning(f"Bot cannot access channel {channel_id}: {error}")

                # Check specific error types
                if error == "not_in_channel":
                    return {
                        "has_access": False,
                        "error": "not_in_channel",
                        "message": "The Slack app is not a member of this channel. Please invite the app to the channel first."
                    }
                elif error == "channel_not_found":
                    return {
                        "has_access": False,
                        "error": "channel_not_found",
                        "message": "Channel not found. It may have been deleted or is not accessible."
                    }
                elif error == "missing_scope":
                    return {
                        "has_access": False,
                        "error": "missing_scope",
                        "message": "The Slack app doesn't have permission to read this channel. Please reinstall the app with correct permissions."
                    }
                else:
                    return {
                        "has_access": False,
                        "error": error,
                        "message": f"Cannot access channel: {error}"
                    }

    @staticmethod
    async def get_channel_info(access_token: str, channel_id: str) -> Dict[str, Any]:
        """
        Get detailed information about a specific channel.

        Args:
            access_token: Decrypted Slack API access token
            channel_id: Slack channel ID

        Returns:
            Channel information dictionary

        Raises:
            Exception: If channel info fetch fails
        """
        async with httpx.AsyncClient() as client:
            response = await client.get(
                "https://slack.com/api/conversations.info",
                headers={"Authorization": f"Bearer {access_token}"},
                params={"channel": channel_id},
                timeout=30.0,
            )
            response.raise_for_status()
            data = response.json()

            if not data.get("ok"):
                error = data.get("error", "Unknown error")
                logger.error(f"Failed to get channel info: {error}")
                raise Exception(f"Failed to get channel info: {error}")

            return data.get("channel", {})
