"""
LangChain tools for Slack integration operations.
"""
from typing import Any, Dict, List, Optional, Type
from datetime import datetime, timedelta
from pydantic import BaseModel, Field
from langchain_core.tools import BaseTool
from asgiref.sync import sync_to_async
from django.utils import timezone
from django.db.models import Q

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
    Messages are saved to the SlackMessage model for tracking.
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
                message_ts = response.get('ts')

                # Determine workspace from account
                workspace_name = slack_channel.account.workspace_name.lower() if slack_channel.account.workspace_name else 'lfb'
                workspace = 'lfb' if 'lfb' in workspace_name else 'hb'

                # Determine user info - use bot user ID for outbound messages
                bot_user_id = slack_channel.account.bot_user_id
                bot_user_name = slack_channel.account.bot_user_id or 'bravo'

                # Save message to SlackMessage model (outbound=True)
                SlackMessage.objects.create(
                    channel=slack_channel,
                    workspace=workspace,
                    slack_user_id=bot_user_id,
                    slack_user_name=bot_user_name,
                    message_text=message,
                    message_ts=message_ts,
                    thread_ts=thread_ts,
                    raw_json=response,
                    is_outbound=True,
                )

                return {
                    'success': True,
                    'message_ts': message_ts,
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


# =============================================================================
# SEARCH SLACK MESSAGES
# =============================================================================


class SearchSlackMessagesInput(BaseModel):
    query: str = Field(description="Search text in Slack messages")
    channel_id: Optional[int] = Field(default=None, description="Filter by SlackChannel ID")
    limit: int = Field(default=10, description="Max results")


class SearchSlackMessagesTool(BaseTool):
    """Search Slack messages by text across monitored channels. Read-only."""

    name: str = "search_slack_messages"
    description: str = """
    Search Slack messages by text content across all channels.
    Optionally filter by specific channel.
    Read-only.
    """
    args_schema: Type[BaseModel] = SearchSlackMessagesInput

    def _run(self, query: str, channel_id: Optional[int] = None, limit: int = 10) -> Dict[str, Any]:
        return self._search_sync(query, channel_id, min(limit, 30))

    async def _arun(self, query: str, channel_id: Optional[int] = None, limit: int = 10) -> Dict[str, Any]:
        return await sync_to_async(self._search_sync)(query, channel_id, min(limit, 30))

    def _search_sync(self, query: str, channel_id: Optional[int], limit: int) -> Dict[str, Any]:
        qs = SlackMessage.objects.select_related("channel", "channel__account").filter(
            message_text__icontains=query
        )

        if channel_id:
            qs = qs.filter(channel_id=channel_id)

        total = qs.count()
        results = []
        for msg in qs.order_by("-message_ts")[:limit]:
            results.append({
                "id": msg.id,
                "channel": msg.channel.channel_name,
                "workspace": msg.channel.account.workspace_name,
                "user": msg.slack_user_name or msg.slack_user_id,
                "text": msg.message_text[:300] if msg.message_text else None,
                "is_thread_reply": bool(msg.thread_ts),
                "timestamp": msg.message_ts,
            })

        if not results:
            return {"message": f"No Slack messages found matching '{query}'.", "count": 0}

        return {"total_matches": total, "showing": len(results), "messages": results}


# =============================================================================
# GET SLACK CHANNELS LIST
# =============================================================================


class GetSlackChannelsInput(BaseModel):
    monitoring_only: bool = Field(default=False, description="Only show channels being actively monitored")


class GetSlackChannelsTool(BaseTool):
    """List Slack channels and their monitoring status. Read-only."""

    name: str = "get_slack_channels"
    description: str = """
    List all connected Slack channels with monitoring status.
    Read-only.
    """
    args_schema: Type[BaseModel] = GetSlackChannelsInput

    def _run(self, monitoring_only: bool = False) -> Dict[str, Any]:
        return self._get_sync(monitoring_only)

    async def _arun(self, monitoring_only: bool = False) -> Dict[str, Any]:
        return await sync_to_async(self._get_sync)(monitoring_only)

    def _get_sync(self, monitoring_only: bool) -> Dict[str, Any]:
        qs = SlackChannel.objects.select_related("account").all()

        if monitoring_only:
            qs = qs.filter(is_monitoring=True)

        results = []
        for ch in qs.order_by("channel_name"):
            results.append({
                "id": ch.id,
                "channel_name": ch.channel_name,
                "workspace": ch.account.workspace_name,
                "is_private": ch.is_private,
                "is_monitoring": ch.is_monitoring,
                "last_fetched_at": str(ch.last_fetched_at) if ch.last_fetched_at else None,
            })

        if not results:
            return {"message": "No Slack channels found.", "count": 0}

        return {"count": len(results), "channels": results}


# =============================================================================
# GET PROJECT SLACK CHANNEL
# =============================================================================


class GetProjectSlackChannelInput(BaseModel):
    project_id: int = Field(description="Project ID to find linked Slack channel for")


class GetProjectSlackChannelTool(BaseTool):
    """Find the Slack channel linked to a project. Read-only."""

    name: str = "get_project_slack_channel"
    description: str = """
    Find which Slack channel is linked to a specific project.
    Read-only.
    """
    args_schema: Type[BaseModel] = GetProjectSlackChannelInput

    def _run(self, project_id: int) -> Dict[str, Any]:
        return self._get_sync(project_id)

    async def _arun(self, project_id: int) -> Dict[str, Any]:
        return await sync_to_async(self._get_sync)(project_id)

    def _get_sync(self, project_id: int) -> Dict[str, Any]:
        try:
            link = ProjectSlackChannel.objects.select_related(
                "project", "slack_channel", "slack_channel__account"
            ).get(project_id=project_id)
        except ProjectSlackChannel.DoesNotExist:
            return {"message": f"No Slack channel linked to project {project_id}.", "linked": False}

        ch = link.slack_channel
        msg_count = ch.messages.count()

        return {
            "linked": True,
            "project_id": project_id,
            "project_name": link.project.name,
            "channel_id": ch.id,
            "channel_name": ch.channel_name,
            "workspace": ch.account.workspace_name,
            "is_monitoring": ch.is_monitoring,
            "total_messages": msg_count,
        }
