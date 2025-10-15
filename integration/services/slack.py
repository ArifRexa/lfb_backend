"""
General Slack service for sending messages and other operations.
"""
import httpx
from typing import Dict, Any
import logging

from integration.models import SlackAccount
from integration.utils.encryption import decrypt_token

logger = logging.getLogger(__name__)


class SlackService:
    """
    Service for general Slack operations like sending messages.
    """

    CHAT_POST_MESSAGE_URL = "https://slack.com/api/chat.postMessage"

    def __init__(self, slack_account: SlackAccount):
        """
        Initialize service with a Slack account.

        Args:
            slack_account: SlackAccount instance with access token
        """
        self.account = slack_account
        self.access_token = decrypt_token(slack_account.access_token)

    def send_message(
        self,
        channel_id: str,
        text: str,
        thread_ts: str = None,
        blocks: list = None
    ) -> Dict[str, Any]:
        """
        Send a message to a Slack channel.

        Args:
            channel_id: Slack channel ID to send message to
            text: Message text
            thread_ts: Optional thread timestamp to reply in thread
            blocks: Optional Block Kit blocks for rich formatting

        Returns:
            API response dictionary
        """
        try:
            payload = {
                "channel": channel_id,
                "text": text,
            }

            if thread_ts:
                payload["thread_ts"] = thread_ts

            if blocks:
                payload["blocks"] = blocks

            with httpx.Client() as client:
                response = client.post(
                    self.CHAT_POST_MESSAGE_URL,
                    headers={
                        "Authorization": f"Bearer {self.access_token}",
                        "Content-Type": "application/json",
                    },
                    json=payload,
                    timeout=30.0,
                )
                response.raise_for_status()
                data = response.json()

                if data.get("ok"):
                    logger.info(f"Message sent successfully to channel {channel_id}")
                else:
                    logger.error(f"Failed to send message: {data.get('error')}")

                return data

        except Exception as e:
            logger.error(f"Error sending Slack message: {e}")
            return {"ok": False, "error": str(e)}
