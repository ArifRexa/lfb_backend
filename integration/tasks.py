"""
Celery tasks for integration app.
Handles periodic message fetching and other background tasks.
"""
from celery import shared_task
import asyncio
import logging

logger = logging.getLogger(__name__)


@shared_task(name='integration.fetch_slack_messages')
def fetch_slack_messages_task():
    """
    Periodic Celery task to fetch messages from all active Slack channels.
    This task should be scheduled to run at regular intervals (e.g., every 5-30 minutes).

    Configure in settings.py CELERY_BEAT_SCHEDULE:

    'fetch-slack-messages': {
        'task': 'integration.fetch_slack_messages',
        'schedule': crontab(minute='*/15'),  # Every 15 minutes
    },
    """
    from integration.services import SlackMessageFetcherService

    logger.info("Starting Celery task: fetch_slack_messages")

    try:
        # Run async function in event loop
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)

        total_messages = loop.run_until_complete(
            SlackMessageFetcherService.fetch_all_active_channels()
        )

        loop.close()

        logger.info(f"Celery task completed: fetched {total_messages} messages")
        return {
            'status': 'success',
            'messages_fetched': total_messages,
        }

    except Exception as e:
        logger.error(f"Celery task failed: {e}", exc_info=True)
        return {
            'status': 'error',
            'error': str(e),
        }


@shared_task(name='integration.fetch_channel_messages')
def fetch_channel_messages_task(channel_id: int):
    """
    Fetch messages for a specific channel.
    Can be triggered manually or scheduled for specific channels.

    Args:
        channel_id: Database ID of the SlackChannel to fetch messages from
    """
    from integration.models import SlackChannel
    from integration.services import SlackMessageFetcherService

    logger.info(f"Starting Celery task: fetch_channel_messages for channel_id={channel_id}")

    try:
        channel = SlackChannel.objects.select_related('account').get(
            id=channel_id,
            is_active=True
        )

        # Run async function in event loop
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)

        messages_count = loop.run_until_complete(
            SlackMessageFetcherService.fetch_and_store_channel_messages(
                channel=channel,
                account=channel.account,
            )
        )

        loop.close()

        logger.info(
            f"Celery task completed: fetched {messages_count} messages "
            f"from channel {channel.channel_name}"
        )
        return {
            'status': 'success',
            'channel_id': channel_id,
            'channel_name': channel.channel_name,
            'messages_fetched': messages_count,
        }

    except SlackChannel.DoesNotExist:
        logger.error(f"Channel with id={channel_id} not found")
        return {
            'status': 'error',
            'error': f'Channel with id={channel_id} not found',
        }
    except Exception as e:
        logger.error(f"Celery task failed: {e}", exc_info=True)
        return {
            'status': 'error',
            'error': str(e),
        }
