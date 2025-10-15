"""
Slack message fetching service.
Handles fetching messages from Slack channels and storing them in the database.
"""
import httpx
from typing import Dict, Any, List, Optional
from datetime import datetime
from django.db import transaction
from django.utils import timezone
from asgiref.sync import sync_to_async
import logging

from integration.models import SlackAccount, SlackChannel, SlackMessage
from integration.utils.encryption import decrypt_token

logger = logging.getLogger(__name__)


class SlackMessageFetcherService:
    """
    Service for fetching and storing Slack messages.
    Provides methods for channel joining, message fetching, and batch processing.
    """

    # Slack API endpoints
    CONVERSATIONS_HISTORY_URL = "https://slack.com/api/conversations.history"
    CONVERSATIONS_JOIN_URL = "https://slack.com/api/conversations.join"
    USERS_INFO_URL = "https://slack.com/api/users.info"

    @staticmethod
    async def join_channel(access_token: str, channel_id: str) -> bool:
        """
        Try to join a public channel.

        Args:
            access_token: Decrypted Slack API access token
            channel_id: Slack channel ID to join

        Returns:
            True if successfully joined, False otherwise
        """
        try:
            async with httpx.AsyncClient() as client:
                response = await client.post(
                    SlackMessageFetcherService.CONVERSATIONS_JOIN_URL,
                    headers={"Authorization": f"Bearer {access_token}"},
                    json={"channel": channel_id},
                    timeout=30.0,
                )
                response.raise_for_status()
                data = response.json()

                if data.get("ok"):
                    logger.info(f"Successfully joined channel {channel_id}")
                    return True
                else:
                    error = data.get("error", "Unknown error")
                    logger.warning(f"Could not join channel {channel_id}: {error}")
                    return False

        except Exception as e:
            logger.warning(f"Error joining channel {channel_id}: {e}")
            return False

    @staticmethod
    async def fetch_messages_from_slack(
        access_token: str,
        channel_id: str,
        oldest: Optional[str] = None,
        limit: int = 100,
        auto_join: bool = True
    ) -> List[Dict[str, Any]]:
        """
        Fetch messages from a Slack channel.

        Args:
            access_token: Decrypted Slack API access token
            channel_id: Channel ID to fetch from
            oldest: Timestamp of oldest message to fetch (for incremental fetching)
            limit: Maximum number of messages to fetch
            auto_join: If True, try to join channel if not_in_channel error occurs

        Returns:
            List of message dictionaries

        Raises:
            Exception: If fetch fails with non-recoverable error
        """
        async with httpx.AsyncClient() as client:
            params = {
                "channel": channel_id,
                "limit": limit,
            }
            if oldest:
                params["oldest"] = oldest

            response = await client.get(
                SlackMessageFetcherService.CONVERSATIONS_HISTORY_URL,
                headers={"Authorization": f"Bearer {access_token}"},
                params=params,
                timeout=30.0,
            )
            response.raise_for_status()
            data = response.json()

            if not data.get("ok"):
                error = data.get("error", "Unknown error")

                # Handle not_in_channel error with auto-join
                if error == "not_in_channel" and auto_join:
                    logger.info(f"Bot not in channel {channel_id}, attempting to join...")

                    # Try to join the channel
                    joined = await SlackMessageFetcherService.join_channel(access_token, channel_id)

                    if joined:
                        # Retry fetching messages after joining
                        logger.info(f"Retrying message fetch for channel {channel_id}")
                        return await SlackMessageFetcherService.fetch_messages_from_slack(
                            access_token, channel_id, oldest, limit, auto_join=False
                        )
                    else:
                        # Could not join - provide helpful error
                        raise Exception(
                            f"Bot is not in channel {channel_id}. "
                            f"Please invite the bot to this channel by typing "
                            f"'/invite @YourBotName' in Slack, or add it via channel settings."
                        )

                logger.error(f"Failed to fetch messages from channel {channel_id}: {error}")
                raise Exception(f"Failed to fetch messages: {error}")

            messages = data.get("messages", [])
            return messages

    @staticmethod
    async def get_user_info(access_token: str, user_id: str) -> Optional[Dict[str, Any]]:
        """
        Get user information from Slack.

        Args:
            access_token: Decrypted Slack API access token
            user_id: Slack user ID

        Returns:
            User info dictionary or None if fetch fails
        """
        try:
            async with httpx.AsyncClient() as client:
                response = await client.get(
                    SlackMessageFetcherService.USERS_INFO_URL,
                    headers={"Authorization": f"Bearer {access_token}"},
                    params={"user": user_id},
                    timeout=30.0,
                )
                response.raise_for_status()
                data = response.json()

                if data.get("ok"):
                    return data.get("user")
        except Exception as e:
            logger.warning(f"Failed to fetch user info for {user_id}: {e}")

        return None

    @staticmethod
    @transaction.atomic
    def save_messages_to_db(
        channel: SlackChannel,
        messages: List[Dict[str, Any]],
        user_names_cache: Optional[Dict[str, str]] = None
    ) -> int:
        """
        Save messages to database.

        Args:
            channel: SlackChannel instance
            messages: List of message data from Slack
            user_names_cache: Optional cache of user_id -> user_name mappings

        Returns:
            Number of new messages saved
        """
        if user_names_cache is None:
            user_names_cache = {}

        saved_count = 0

        for msg_data in messages:
            message_ts = msg_data.get("ts")
            if not message_ts:
                continue

            # Check if message already exists
            if SlackMessage.objects.filter(channel=channel, message_ts=message_ts).exists():
                continue

            # Extract message details
            slack_user_id = msg_data.get("user")
            slack_user_name = user_names_cache.get(slack_user_id) if slack_user_id else None

            message_text = msg_data.get("text", "")
            thread_ts = msg_data.get("thread_ts")

            # Create message record
            SlackMessage.objects.create(
                channel=channel,
                slack_user_id=slack_user_id,
                slack_user_name=slack_user_name,
                message_text=message_text,
                message_ts=message_ts,
                thread_ts=thread_ts,
                raw_json=msg_data,
            )
            saved_count += 1

        return saved_count

    @staticmethod
    async def fetch_and_store_channel_messages(channel: SlackChannel, account: SlackAccount) -> int:
        """
        Fetch and store messages for a single channel.

        Args:
            channel: SlackChannel instance to fetch messages from
            account: SlackAccount instance for authentication

        Returns:
            Number of new messages saved
        """
        try:
            # Decrypt access token
            access_token = decrypt_token(account.access_token)

            # Fetch messages (only new ones since last fetch)
            oldest = channel.last_message_ts if channel.last_message_ts else None
            messages = await SlackMessageFetcherService.fetch_messages_from_slack(
                access_token=access_token,
                channel_id=channel.channel_id,
                oldest=oldest,
            )

            if not messages:
                logger.info(f"No new messages for channel: {channel.channel_name}")
                return 0

            # Sort messages by timestamp (oldest first)
            messages.sort(key=lambda x: x.get("ts", ""))

            # Build user names cache for efficiency
            user_names_cache = {}
            unique_user_ids = set(msg.get("user") for msg in messages if msg.get("user"))

            for user_id in unique_user_ids:
                user_info = await SlackMessageFetcherService.get_user_info(access_token, user_id)
                if user_info:
                    user_names_cache[user_id] = user_info.get("real_name") or user_info.get("name")

            # Save to database (wrap sync function in sync_to_async)
            saved_count = await sync_to_async(SlackMessageFetcherService.save_messages_to_db)(
                channel=channel,
                messages=messages,
                user_names_cache=user_names_cache,
            )

            # Update channel's last fetched timestamp
            if messages:
                latest_ts = max(msg.get("ts", "") for msg in messages)
                channel.last_message_ts = latest_ts

            channel.last_fetched_at = timezone.now()
            await sync_to_async(channel.save)(update_fields=['last_message_ts', 'last_fetched_at'])

            logger.info(
                f"Fetched and stored {saved_count} messages from channel: {channel.channel_name}"
            )
            return saved_count

        except Exception as e:
            logger.error(f"Error fetching messages for channel {channel.channel_name}: {e}")
            return 0

    @staticmethod
    async def fetch_all_active_channels() -> int:
        """
        Fetch messages for all active channels across all accounts.
        Used by scheduled Celery task.

        Returns:
            Total number of messages fetched
        """
        logger.info("Starting scheduled message fetch for all active channels")

        # Get all active channels (wrap ORM query in sync_to_async)
        @sync_to_async
        def get_active_channels():
            return list(SlackChannel.objects.filter(
                is_monitoring=True,
                is_active=True
            ).select_related('account'))

        active_channels = await get_active_channels()

        logger.info(f"Found {len(active_channels)} active channels to fetch")

        total_messages = 0
        for channel in active_channels:
            messages_count = await SlackMessageFetcherService.fetch_and_store_channel_messages(
                channel=channel,
                account=channel.account,
            )
            total_messages += messages_count

        logger.info(f"Completed scheduled fetch. Total messages fetched: {total_messages}")
        return total_messages
