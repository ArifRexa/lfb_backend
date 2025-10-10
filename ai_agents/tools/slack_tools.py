"""
LangChain tools for Slack integration operations.
"""
from typing import Any, Dict, List, Optional, Type
from datetime import datetime, timedelta
from pydantic import BaseModel, Field
from langchain_core.tools import BaseTool
from django.utils import timezone

from integration.models.slack import SlackChannel, SlackMessage, ProjectSlackChannel
from integration.services.slack import SlackService


class GetSlackMessagesInput(BaseModel):
    """Input schema for GetSlackMessagesTool."""
    project_id: Optional[int] = Field(
        default=None,
        description="ID of project to get Slack messages for (uses project's linked channel)"
    )
    channel_id: Optional[int] = Field(
        default=None,
        description="Direct Slack channel ID to get messages from"
    )
    hours_back: int = Field(
        default=24,
        description="How many hours back to fetch messages (default: 24)"
    )
    limit: int = Field(
        default=50,
        description="Maximum number of messages to return"
    )


class GetSlackMessagesTool(BaseTool):
    """
    Tool to get recent messages from a Slack channel.
    Can fetch messages for a project's linked channel or a specific channel.
    """
    name: str = "get_slack_messages"
    description: str = """
    Get recent messages from a Slack channel.
    You can either provide a project_id (to get messages from its linked Slack channel)
    or a channel_id (to get messages from a specific Slack channel).
    Returns: List of messages with text, user, timestamp, and thread information.
    Use this to analyze recent conversations related to a project.
    """
    args_schema: Type[BaseModel] = GetSlackMessagesInput

    def _run(
        self,
        project_id: Optional[int] = None,
        channel_id: Optional[int] = None,
        hours_back: int = 24,
        limit: int = 50
    ) -> List[Dict[str, Any]]:
        """Execute the tool."""
        try:
            # Determine which channel to query
            slack_channel = None

            if project_id:
                # Get channel linked to project
                try:
                    project_link = ProjectSlackChannel.objects.select_related('slack_channel').get(
                        project_id=project_id
                    )
                    slack_channel = project_link.slack_channel
                except ProjectSlackChannel.DoesNotExist:
                    return [{'error': f'No Slack channel linked to project {project_id}'}]

            elif channel_id:
                # Get channel directly
                try:
                    slack_channel = SlackChannel.objects.get(id=channel_id)
                except SlackChannel.DoesNotExist:
                    return [{'error': f'Slack channel {channel_id} not found'}]

            else:
                return [{'error': 'Must provide either project_id or channel_id'}]

            # Calculate time threshold
            time_threshold = timezone.now() - timedelta(hours=hours_back)

            # Get messages
            messages = SlackMessage.objects.filter(
                channel=slack_channel,
                created_at__gte=time_threshold
            ).order_by('-created_at')[:limit]

            result = []
            for msg in messages:
                result.append({
                    'id': msg.id,
                    'text': msg.message_text,
                    'user_id': msg.slack_user_id,
                    'user_name': msg.slack_user_name,
                    'timestamp': str(msg.created_at),
                    'message_ts': msg.message_ts,
                    'thread_ts': msg.thread_ts,
                    'is_thread_reply': bool(msg.thread_ts and msg.thread_ts != msg.message_ts),
                    'channel_name': slack_channel.channel_name,
                })

            return result

        except Exception as e:
            return [{'error': f'Failed to fetch Slack messages: {str(e)}'}]

    async def _arun(self, *args, **kwargs):
        """Async version - not implemented."""
        raise NotImplementedError("Async not supported")


class SendSlackMessageInput(BaseModel):
    """Input schema for SendSlackMessageTool."""
    project_id: Optional[int] = Field(
        default=None,
        description="ID of project to send message to (uses project's linked channel)"
    )
    channel_id: Optional[int] = Field(
        default=None,
        description="Direct Slack channel ID to send message to"
    )
    message: str = Field(description="Message text to send")
    thread_ts: Optional[str] = Field(
        default=None,
        description="Thread timestamp to reply in (for threaded replies)"
    )


class SendSlackMessageTool(BaseTool):
    """
    Tool to send a message to a Slack channel.
    Use this to notify stakeholders or respond to conversations.
    """
    name: str = "send_slack_message"
    description: str = """
    Send a message to a Slack channel.
    You can either provide a project_id (to send to its linked Slack channel)
    or a channel_id (to send to a specific Slack channel).
    Optionally provide thread_ts to reply in a specific thread.
    Use this to notify team members about task updates or ask clarifying questions.
    Returns: Success status and message timestamp.
    """
    args_schema: Type[BaseModel] = SendSlackMessageInput

    def _run(
        self,
        message: str,
        project_id: Optional[int] = None,
        channel_id: Optional[int] = None,
        thread_ts: Optional[str] = None
    ) -> Dict[str, Any]:
        """Execute the tool."""
        try:
            # Determine which channel to use
            slack_channel = None

            if project_id:
                try:
                    project_link = ProjectSlackChannel.objects.select_related(
                        'slack_channel__account'
                    ).get(project_id=project_id)
                    slack_channel = project_link.slack_channel
                except ProjectSlackChannel.DoesNotExist:
                    return {'error': f'No Slack channel linked to project {project_id}'}

            elif channel_id:
                try:
                    slack_channel = SlackChannel.objects.select_related('account').get(id=channel_id)
                except SlackChannel.DoesNotExist:
                    return {'error': f'Slack channel {channel_id} not found'}

            else:
                return {'error': 'Must provide either project_id or channel_id'}

            # Send message via Slack service
            slack_service = SlackService(slack_channel.account)
            response = slack_service.send_message(
                channel_id=slack_channel.channel_id,
                text=message,
                thread_ts=thread_ts
            )

            if response.get('ok'):
                return {
                    'success': True,
                    'message_ts': response.get('ts'),
                    'channel': slack_channel.channel_name,
                    'message': 'Message sent successfully'
                }
            else:
                return {
                    'success': False,
                    'error': response.get('error', 'Unknown error sending message')
                }

        except Exception as e:
            return {'error': f'Failed to send Slack message: {str(e)}'}

    async def _arun(self, *args, **kwargs):
        """Async version - not implemented."""
        raise NotImplementedError("Async not supported")
