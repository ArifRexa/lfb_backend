"""
apps/social/notifications.py

Slack notification helpers for the S-workstream.

Wraps the existing D11 Slack infrastructure. Adapt the import path
to match your project's Slack notification service.
"""
import logging

logger = logging.getLogger(__name__)


SOCIAL_TEAM_CHANNEL = '#scout-social-team'
SOCIAL_STRATEGY_CHANNEL = '#scout-social-strategy'  # for Michael + Andy reports


def notify_slack_social(message: str, channel: str = None):
    """Post a message to the social team Slack channel.
    
    Wraps existing D11 infrastructure.
    """
    target_channel = channel or SOCIAL_TEAM_CHANNEL
    
    try:
        # ADAPT: import your existing Slack notification service
        from apps.notifications.slack import post_to_channel
        post_to_channel(channel=target_channel, message=message)
    except Exception:
        logger.exception(f"Failed to post Slack message to {target_channel}")


def notify_strategy(message: str):
    """Post to the strategy channel (Michael + Andy)."""
    notify_slack_social(message, channel=SOCIAL_STRATEGY_CHANNEL)
