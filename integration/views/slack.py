"""
API views for Slack integration.
Provides endpoints for OAuth flow, channel management, and message access.
"""
from drf_spectacular.utils import extend_schema, extend_schema_view, OpenApiParameter
from drf_spectacular.types import OpenApiTypes
from rest_framework import serializers, status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.permissions import IsAuthenticated, AllowAny
from django.shortcuts import redirect
from django.conf import settings
from django.db.models import Q
from django.http import HttpResponse
from urllib.parse import urlencode
import logging
import asyncio
import jwt
import time

from integration.models import SlackAccount, SlackChannel, SlackMessage, ProjectSlackChannel
from integration.serializers import (
    SlackAccountSerializer,
    SlackChannelSerializer,
    SlackChannelSelectionSerializer,
    SlackMessageSerializer,
    SlackMessageListSerializer,
    ProjectSlackChannelSerializer,
    ConnectChannelToProjectSerializer,
    SlackAccountWithAuthSerializer,
)
from integration.services import SlackOAuthService, SlackMessageFetcherService
from integration.utils.encryption import decrypt_token
from project.models import Project

logger = logging.getLogger(__name__)


@extend_schema_view()
class SlackViewSet(viewsets.GenericViewSet):
    """
    ViewSet for Slack integration endpoints.
    Handles OAuth flow, workspace management, channel syncing, and message fetching.
    """
    permission_classes = [IsAuthenticated]
    serializer_class = serializers.Serializer

    @extend_schema(
        parameters=[
            OpenApiParameter(
                name="project_id",
                description="project ID from where it requests the channels to be connected to the project",
                required=False,
                type=OpenApiTypes.INT,
                location=OpenApiParameter.QUERY
            )
        ],
        responses={
            200: {
                "type": "object",
                "properties": {
                    "authorization_url": {"type": "string", "example": "https://slack.com/oauth/v2/authorize?..."},
                    "user_id": {"type": "integer", "example": 1},
                    "project_id": {"type": "integer", "example": 123},
                    "existing_workspaces": {"type": "array", "items": {"type": "object"}},
                    "message": {"type": "string", "example": "Please visit the authorization_url to connect your Slack account"}
                }
            }
        }
    )
    @action(detail=False, methods=['get'], url_path='connect')
    def connect(self, request):
        """
        Get Slack OAuth authorization URL with project context.

        Returns the OAuth URL for the user to authorize the Slack app.
        The state parameter contains JWT with user_id and optional project_id.

        Query Parameters:
            project_id: Optional project ID to link after authorization

        Example:
            GET /api/v1/integration/slack/connect?project_id=123

        Response:
            {
                "authorization_url": "https://slack.com/oauth/v2/authorize?...",
                "user_id": 1,
                "project_id": 123,
                "existing_workspaces": [...],
                "message": "Please visit the authorization_url to connect your Slack account"
            }
        """
        user = request.user
        project_id = request.query_params.get('project_id')

        # Create JWT state with user_id and optional project_id
        payload = {
            "user_id": user.id,
            "exp": int(time.time()) + 1800  # 5 minutes expiry
        }

        if project_id:
            try:
                # Validate project exists and user has access
                project = Project.objects.get(id=int(project_id))
                # Add project ownership/access validation here if needed
                payload["project_id"] = int(project_id)
            except (Project.DoesNotExist, ValueError):
                return Response(
                    {"error": "Invalid project_id"},
                    status=status.HTTP_400_BAD_REQUEST
                )

        secret_key = getattr(settings, 'SECRET_KEY', 'default-secret')
        state = jwt.encode(payload, secret_key, algorithm="HS256")

        auth_url = SlackOAuthService.get_authorization_url(state=state)
        logger.info(f"Generated Slack OAuth URL for user: {user.email}, project_id: {project_id}")

        # Get existing workspaces
        existing_workspaces = SlackAccount.objects.filter(
            user=user,
            is_active=True
        ).order_by('-created_at')

        workspaces_serializer = SlackAccountWithAuthSerializer(
            existing_workspaces,
            many=True,
            context={'request': request, 'project_id': project_id}
        )

        response_data = {
            "authorization_url": auth_url,
            "user_id": user.id,
            "existing_workspaces": workspaces_serializer.data,
            "message": "Please visit the authorization_url to connect your Slack account"
        }

        if project_id:
            response_data["project_id"] = int(project_id)

        return Response(response_data)

    @action(detail=False, methods=['get'], url_path='callback', authentication_classes=[],
            permission_classes=[AllowAny])
    def callback(self, request):
        """
        Handle Slack OAuth callback with redirect to frontend.

        Receives authorization code from Slack, exchanges it for access token,
        saves the workspace connection, and redirects to frontend with results.

        Query Parameters:
            code: OAuth authorization code (required)
            state: JWT state containing user_id and optional project_id (required)

        Response:
            Redirects to frontend with query parameters indicating success/failure
        """
        code = request.query_params.get('code')
        state = request.query_params.get('state')
        frontend_url = getattr(settings, 'FRONTEND_URL', 'http://localhost:5173')

        # Initialize variables that we'll try to extract
        project_id = None
        workspace_id = None
        workspace_name = None

        if not code:
            return self._redirect_to_frontend(
                frontend_url=frontend_url,
                project_id=project_id,
                success=False,
                error="Missing authorization code",
                workspace_id=workspace_id,
                workspace_name=workspace_name
            )

        if not state:
            return self._redirect_to_frontend(
                frontend_url=frontend_url,
                project_id=project_id,
                success=False,
                error="Invalid or missing state parameter",
                workspace_id=workspace_id,
                workspace_name=workspace_name
            )

        try:
            # Decode JWT state
            from user.models import User
            secret_key = getattr(settings, 'SECRET_KEY', 'default-secret')

            try:
                payload = jwt.decode(state, secret_key, algorithms=["HS256"])
                user_id = payload.get("user_id")
                project_id = payload.get("project_id")
            except jwt.ExpiredSignatureError:
                return self._redirect_to_frontend(
                    frontend_url=frontend_url,
                    project_id=project_id,
                    success=False,
                    error="Authorization expired. Please try again.",
                    workspace_id=workspace_id,
                    workspace_name=workspace_name
                )
            except jwt.InvalidTokenError:
                return self._redirect_to_frontend(
                    frontend_url=frontend_url,
                    project_id=project_id,
                    success=False,
                    error="Invalid authorization token.",
                    workspace_id=workspace_id,
                    workspace_name=workspace_name
                )

            user = User.objects.get(id=user_id)

            # Exchange code for token
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            oauth_data = loop.run_until_complete(
                SlackOAuthService.exchange_code_for_token(code)
            )

            # Save account
            account = SlackOAuthService.save_slack_account(user, oauth_data)

            loop.close()

            # Update workspace info
            workspace_id = account.workspace_id
            workspace_name = account.workspace_name

            logger.info(f"Successfully connected Slack workspace: {account.workspace_name}")

            # Redirect to frontend with success parameters
            return self._redirect_to_frontend(
                frontend_url=frontend_url,
                project_id=project_id,
                success=True,
                message=f"Successfully connected to {account.workspace_name}",
                workspace_id=workspace_id,
                workspace_name=workspace_name
            )

        except Exception as e:
            logger.error(f"OAuth callback error: {e}")
            return self._redirect_to_frontend(
                frontend_url=frontend_url,
                project_id=project_id,
                success=False,
                error=str(e),
                workspace_id=workspace_id,
                workspace_name=workspace_name
            )

    @extend_schema(
        responses={
            200: SlackAccountSerializer(many=True)
        }
    )
    @action(detail=False, methods=['get'], url_path='workspaces')
    def workspaces(self, request):
        """
        Get all connected Slack workspaces for the authenticated user.

        Example:
            GET /api/v1/integration/slack/workspaces

        Response:
            [
                {
                    "id": 1,
                    "workspace_id": "T1234567890",
                    "workspace_name": "My Workspace",
                    "team_name": "My Workspace",
                    "bot_user_id": "U1234567890",
                    "created_at": "2025-01-01T00:00:00Z",
                    "updated_at": "2025-01-01T00:00:00Z"
                }
            ]
        """
        accounts = SlackAccount.objects.filter(
            user=request.user,
            is_active=True
        ).order_by('-created_at')

        serializer = SlackAccountSerializer(accounts, many=True)
        return Response(serializer.data)

    @extend_schema(
        parameters=[
            OpenApiParameter(
                name="workspace_id",
                description="Slack workspace ID",
                required=True,
                type=OpenApiTypes.STR,
                location=OpenApiParameter.PATH
            )
        ],
        responses={
            200: {
                "type": "object",
                "properties": {
                    "channels": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "channel_id": {"type": "string", "example": "C1234567890"},
                                "channel_name": {"type": "string", "example": "general"},
                                "is_private": {"type": "boolean", "example": False},
                                "is_member": {"type": "boolean", "example": True},
                                "num_members": {"type": "integer", "example": 10}
                            }
                        }
                    },
                    "message": {"type": "string", "example": "All public channels are shown. Private channels only appear if the Slack app has been added to them..."}
                }
            }
        }
    )
    @action(detail=False, methods=['get'], url_path='channels/(?P<workspace_id>[^/.]+)')
    def channels(self, request, workspace_id=None):
        """
        Get all channels for a specific workspace (fetched live from Slack).

        Note: Due to Slack API limitations, private channels only appear if the bot is a member.
        All public channels are shown regardless of membership.

        Example:
            GET /api/v1/integration/slack/channels/T1234567890

        Response:
            {
                "channels": [
                    {
                        "channel_id": "C1234567890",
                        "channel_name": "general",
                        "is_private": false,
                        "is_member": true,
                        "num_members": 10
                    }
                ],
                "message": "All public channels are shown. Private channels only appear..."
            }
        """
        account = SlackAccount.objects.filter(
            user=request.user,
            workspace_id=workspace_id,
            is_active=True
        ).first()

        if not account:
            return Response(
                {"error": "Workspace not found"},
                status=status.HTTP_404_NOT_FOUND
            )

        # Fetch channels live from Slack
        access_token = decrypt_token(account.access_token)

        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            channels_data = loop.run_until_complete(
                SlackOAuthService.fetch_channels(access_token)
            )
        finally:
            loop.close()

        # Format response with relevant fields
        channels = []
        for channel in channels_data:
            channels.append({
                "channel_id": channel.get("id"),
                "channel_name": channel.get("name"),
                "is_private": channel.get("is_private", False),
                "is_member": channel.get("is_member", False),
                "num_members": channel.get("num_members", 0),
            })

        return Response({
            "channels": channels,
            "message": "All public channels are shown. Private channels only appear if the Slack app has been added to them. If you don't see a private channel, please invite the Slack app to that channel first, then refresh this list."
        })

    # @action(detail=False, methods=['post'], url_path='channels/select')
    # def select_channels(self, request):
    #     """
    #     Select which channels to monitor for message fetching.
    #
    #     Request Body:
    #         {
    #             "workspace_id": "T1234567890",
    #             "channel_ids": ["C1234567890", "C0987654321"]
    #         }
    #
    #     Response:
    #         {
    #             "message": "Successfully updated 2 channels",
    #             "active_channels": ["C1234567890", "C0987654321"]
    #         }
    #     """
    #     serializer = SlackChannelSelectionSerializer(data=request.data)
    #     serializer.is_valid(raise_exception=True)
    #
    #     workspace_id = serializer.validated_data['workspace_id']
    #     channel_ids = serializer.validated_data['channel_ids']
    #
    #     # Find the account
    #     account = SlackAccount.objects.filter(
    #         user=request.user,
    #         workspace_id=workspace_id,
    #         is_active=True
    #     ).first()
    #
    #     if not account:
    #         return Response(
    #             {"error": "Workspace not found"},
    #             status=status.HTTP_404_NOT_FOUND
    #         )
    #
    #     # Get all channels for this account
    #     channels = SlackChannel.objects.filter(account=account, is_active=True)
    #
    #     # Update is_monitoring status
    #     updated_count = 0
    #     for channel in channels:
    #         should_monitor = channel.channel_id in channel_ids
    #         if channel.is_monitoring != should_monitor:
    #             channel.is_monitoring = should_monitor
    #             channel.save(update_fields=['is_monitoring'])
    #             updated_count += 1
    #
    #     logger.info(
    #         f"Updated channel selection for workspace {account.workspace_name}: "
    #         f"{updated_count} channels modified"
    #     )
    #
    #     return Response({
    #         "message": f"Successfully updated {updated_count} channels",
    #         "active_channels": channel_ids,
    #     })

    @extend_schema(
        parameters=[
            OpenApiParameter(
                name="channel_id",
                description="Slack channel ID",
                required=True,
                type=OpenApiTypes.STR,
                location=OpenApiParameter.PATH
            ),
            OpenApiParameter(
                name="limit",
                description="Number of messages to retrieve",
                required=False,
                type=OpenApiTypes.INT,
                location=OpenApiParameter.QUERY,
                default=100
            )
        ],
        responses={
            200: SlackMessageListSerializer(many=True)
        }
    )
    @action(detail=False, methods=['get'], url_path='messages/(?P<channel_id>[^/.]+)')
    def messages(self, request, channel_id=None):
        """
        Retrieve stored messages for a specific channel.

        Query Parameters:
            limit: Number of messages to retrieve (default: 100)

        Example:
            GET /api/v1/integration/slack/messages/C1234567890?limit=50

        Response:
            [
                {
                    "id": 1,
                    "slack_user_id": "U1234567890",
                    "slack_user_name": "John Doe",
                    "message_text": "Hello world",
                    "message_ts": "1234567890.123456",
                    "thread_ts": null,
                    "channel_name": "general",
                    "created_at": "2025-01-01T00:00:00Z"
                }
            ]
        """
        limit = int(request.query_params.get('limit', 100))

        # Find the channel
        channel = SlackChannel.objects.filter(
            channel_id=channel_id,
            account__user=request.user,
            is_active=True
        ).first()

        if not channel:
            return Response(
                {"error": "Channel not found"},
                status=status.HTTP_404_NOT_FOUND
            )

        # Get messages
        messages = SlackMessage.objects.filter(
            channel=channel,
            is_active=True
        ).order_by('-message_ts')[:limit]

        serializer = SlackMessageListSerializer(messages, many=True)
        return Response(serializer.data)

    @extend_schema(
        parameters=[
            OpenApiParameter(
                name="channel_id",
                description="Slack channel ID",
                required=True,
                type=OpenApiTypes.STR,
                location=OpenApiParameter.PATH
            )
        ],
        request=None,
        responses={
            200: {
                "type": "object",
                "properties": {
                    "message": {"type": "string", "example": "Successfully fetched 10 new messages"},
                    "channel_name": {"type": "string", "example": "general"},
                    "messages_count": {"type": "integer", "example": 10}
                }
            }
        }
    )
    @action(detail=False, methods=['post'], url_path='messages/fetch/(?P<channel_id>[^/.]+)')
    def fetch_messages(self, request, channel_id=None):
        """
        Manually trigger message fetch for a specific channel.

        Example:
            POST /api/v1/integration/slack/messages/fetch/C1234567890

        Response:
            {
                "message": "Successfully fetched 10 new messages",
                "channel_name": "general",
                "messages_count": 10
            }
        """
        # Find the channel
        channel = SlackChannel.objects.filter(
            channel_id=channel_id,
            account__user=request.user,
            is_active=True
        ).select_related('account').first()

        if not channel:
            return Response(
                {"error": "Channel not found"},
                status=status.HTTP_404_NOT_FOUND
            )

        # Fetch messages
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        messages_count = loop.run_until_complete(
            SlackMessageFetcherService.fetch_and_store_channel_messages(
                channel=channel,
                account=channel.account,
            )
        )
        loop.close()

        return Response({
            "message": f"Successfully fetched {messages_count} new messages",
            "channel_name": channel.channel_name,
            "messages_count": messages_count,
        })

    @extend_schema(
        parameters=[
            OpenApiParameter(
                name="workspace_id",
                description="Slack workspace ID",
                required=True,
                type=OpenApiTypes.STR,
                location=OpenApiParameter.PATH
            )
        ],
        request=None,
        responses={
            200: {
                "type": "object",
                "properties": {
                    "message": {"type": "string", "example": "Successfully disconnected workspace: My Workspace"}
                }
            }
        }
    )
    @action(detail=False, methods=['post'], url_path='disconnect/(?P<workspace_id>[^/.]+)')
    def disconnect(self, request, workspace_id=None):
        """
        Disconnect a Slack workspace (soft delete).

        Example:
            POST /api/v1/integration/slack/disconnect/T1234567890

        Response:
            {
                "message": "Successfully disconnected workspace: My Workspace"
            }
        """
        account = SlackAccount.objects.filter(
            user=request.user,
            workspace_id=workspace_id,
            is_active=True
        ).first()

        if not account:
            return Response(
                {"error": "Workspace not found"},
                status=status.HTTP_404_NOT_FOUND
            )

        workspace_name = account.workspace_name

        # Soft delete (using ModelMixin is_active)
        account.is_active = False
        account.save(update_fields=['is_active'])

        logger.info(f"Disconnected workspace: {workspace_name} (user: {request.user.email})")

        return Response({
            "message": f"Successfully disconnected workspace: {workspace_name}",
        })

    # @action(detail=False, methods=['post'], url_path='channels/sync/(?P<workspace_id>[^/.]+)')
    # def sync_channels(self, request, workspace_id=None):
    #     """
    #     Manually sync channels from Slack workspace.
    #
    #     Example:
    #         POST /api/v1/integration/slack/channels/sync/T1234567890
    #
    #     Response:
    #         {
    #             "message": "Successfully synced 15 channels",
    #             "channels_count": 15
    #         }
    #     """
    #     account = SlackAccount.objects.filter(
    #         user=request.user,
    #         workspace_id=workspace_id,
    #         is_active=True
    #     ).first()
    #
    #     if not account:
    #         return Response(
    #             {"error": "Workspace not found"},
    #             status=status.HTTP_404_NOT_FOUND
    #         )
    #
    #     # Sync channels
    #     access_token = decrypt_token(account.access_token)
    #
    #     loop = asyncio.new_event_loop()
    #     asyncio.set_event_loop(loop)
    #     channels_data = loop.run_until_complete(
    #         SlackOAuthService.fetch_channels(access_token)
    #     )
    #     loop.close()
    #
    #     channels = SlackOAuthService.sync_channels(account, channels_data)
    #
    #     return Response({
    #         "message": f"Successfully synced {len(channels)} channels",
    #         "channels_count": len(channels),
    #     })

    @extend_schema(
        request=ConnectChannelToProjectSerializer,
        responses={
            200: {
                "type": "object",
                "properties": {
                    "message": {"type": "string", "example": "Successfully connected channel to project"},
                    "project_id": {"type": "integer", "example": 123},
                    "project_name": {"type": "string", "example": "My Project"},
                    "channel_id": {"type": "string", "example": "C1234567890"},
                    "channel_name": {"type": "string", "example": "general"},
                    "workspace_id": {"type": "string", "example": "T1234567890"},
                    "workspace_name": {"type": "string", "example": "My Workspace"}
                }
            },
            403: {
                "type": "object",
                "properties": {
                    "error": {"type": "string", "example": "not_in_channel"},
                    "message": {"type": "string", "example": "The Slack app is not a member of this channel. Please invite the app to the channel first."},
                    "invite_instructions": {"type": "string", "example": "In Slack, go to the channel and type: /invite @YourApp"}
                }
            }
        }
    )
    @action(detail=False, methods=['post'], url_path='connect-channel-to-project')
    def connect_channel_to_project(self, request):
        """
        Connect a Slack channel to a project.
        Verifies bot has access to the channel before connecting.

        Request Body:
            {
                "project_id": 123,
                "channel_id": "C1234567890",
                "workspace_id": "T1234567890"
            }

        Response (Success):
            {
                "message": "Successfully connected channel to project",
                "project_id": 123,
                "project_name": "My Project",
                "channel_name": "general",
                "workspace_name": "My Workspace"
            }

        Response (No Access):
            {
                "error": "not_in_channel",
                "message": "The Slack app is not a member of this channel. Please invite the app to the channel first.",
                "invite_instructions": "In Slack, type: /invite @YourAppName in the #channel"
            }
        """
        # Validate request data
        project_id = request.data.get('project_id')
        channel_id = request.data.get('channel_id')
        workspace_id = request.data.get('workspace_id')

        if not all([project_id, channel_id, workspace_id]):
            return Response(
                {"error": "project_id, channel_id, and workspace_id are required"},
                status=status.HTTP_400_BAD_REQUEST
            )

        # Validate project exists and user has access
        try:
            project = Project.objects.get(id=project_id)
            # Add project ownership/access validation here if needed
        except Project.DoesNotExist:
            return Response(
                {"error": "Project not found"},
                status=status.HTTP_404_NOT_FOUND
            )

        # Find the workspace account
        account = SlackAccount.objects.filter(
            user=request.user,
            workspace_id=workspace_id,
            is_active=True
        ).first()

        if not account:
            return Response(
                {"error": "Workspace not found or not connected"},
                status=status.HTTP_404_NOT_FOUND
            )

        # Decrypt token for API calls
        access_token = decrypt_token(account.access_token)

        # STEP 1: Verify bot has access to the channel
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)

        try:
            access_check = loop.run_until_complete(
                SlackOAuthService.check_channel_access(access_token, channel_id)
            )

            if not access_check.get("has_access"):
                # Bot cannot access channel - return error with instructions
                error_type = access_check.get("error", "unknown")
                error_message = access_check.get("message", "Cannot access channel")

                logger.warning(
                    f"Cannot connect channel {channel_id} to project {project.name}: {error_message}"
                )

                return Response(
                    {
                        "error": error_type,
                        "message": error_message,
                        "invite_instructions": f"In Slack, go to the channel and type: /invite @{account.bot_user_id or 'YourApp'}"
                    },
                    status=status.HTTP_403_FORBIDDEN
                )

            # STEP 2: Get channel info
            channel_info = loop.run_until_complete(
                SlackOAuthService.get_channel_info(access_token, channel_id)
            )

        finally:
            loop.close()

        # STEP 3: Save/update channel in database
        channel, created = SlackChannel.objects.update_or_create(
            account=account,
            channel_id=channel_id,
            defaults={
                "channel_name": channel_info.get("name"),
                "is_private": channel_info.get("is_private", False),
                "is_monitoring": True,  # Enable monitoring for connected channels
                "is_active": True,
            }
        )

        logger.info(f"Channel {channel.channel_name} {'created' if created else 'updated'} in database")

        # STEP 4: Create project-channel link
        project_channel, link_created = ProjectSlackChannel.objects.update_or_create(
            project=project,
            defaults={'slack_channel': channel, 'is_active': True}
        )

        action_text = "connected" if link_created else "updated"
        logger.info(
            f"Successfully {action_text} channel {channel.channel_name} to project {project.name}"
        )

        return Response({
            "message": f"Successfully {action_text} channel to project",
            "project_id": project.id,
            "project_name": project.name,
            "channel_id": channel.channel_id,
            "channel_name": channel.channel_name,
            "workspace_id": account.workspace_id,
            "workspace_name": account.workspace_name,
        })

    @extend_schema(
        parameters=[
            OpenApiParameter(
                name="project_id",
                description="Project ID",
                required=True,
                type=OpenApiTypes.INT,
                location=OpenApiParameter.PATH
            )
        ],
        responses={
            200: ProjectSlackChannelSerializer,
            404: {
                "type": "object",
                "properties": {
                    "message": {"type": "string", "example": "No Slack channel connected to this project"}
                }
            }
        }
    )
    @action(detail=False, methods=['get'], url_path='project-channel/(?P<project_id>[^/.]+)')
    def get_project_channel(self, request, project_id=None):
        """
        Get the connected Slack channel for a project.

        Example:
            GET /api/v1/integration/slack/project-channel/123

        Response:
            {
                "id": 1,
                "project_id": 123,
                "project_name": "My Project",
                "channel_id": "C1234567890",
                "channel_name": "general",
                "workspace_id": "T1234567890",
                "workspace_name": "My Workspace",
                "created_at": "2025-01-01T00:00:00Z"
            }
        """
        try:
            project = Project.objects.get(id=project_id)
        except Project.DoesNotExist:
            return Response(
                {"error": "Project not found"},
                status=status.HTTP_404_NOT_FOUND
            )

        try:
            project_channel = ProjectSlackChannel.objects.select_related(
                'project', 'slack_channel', 'slack_channel__account'
            ).get(project=project, is_active=True)

            serializer = ProjectSlackChannelSerializer(project_channel)
            return Response(serializer.data)

        except ProjectSlackChannel.DoesNotExist:
            return Response(
                {"message": "No Slack channel connected to this project"},
                status=status.HTTP_404_NOT_FOUND
            )

    @extend_schema(
        parameters=[
            OpenApiParameter(
                name="project_id",
                description="Project ID",
                required=True,
                type=OpenApiTypes.INT,
                location=OpenApiParameter.PATH
            )
        ],
        request=None,
        responses={
            200: {
                "type": "object",
                "properties": {
                    "message": {"type": "string", "example": "Successfully disconnected channel from project"}
                }
            }
        }
    )
    @action(detail=False, methods=['delete'], url_path='disconnect-project-channel/(?P<project_id>[^/.]+)')
    def disconnect_project_channel(self, request, project_id=None):
        """
        Disconnect Slack channel from a project.

        Example:
            DELETE /api/v1/integration/slack/disconnect-project-channel/123

        Response:
            {
                "message": "Successfully disconnected channel from project"
            }
        """
        try:
            project = Project.objects.get(id=project_id)
        except Project.DoesNotExist:
            return Response(
                {"error": "Project not found"},
                status=status.HTTP_404_NOT_FOUND
            )

        try:
            project_channel = ProjectSlackChannel.objects.get(
                project=project,
                is_active=True
            )

            # Soft delete
            project_channel.is_active = False
            project_channel.save(update_fields=['is_active'])

            logger.info(f"Disconnected Slack channel from project {project.name}")

            return Response({
                "message": "Successfully disconnected channel from project"
            })

        except ProjectSlackChannel.DoesNotExist:
            return Response(
                {"error": "No channel connection found"},
                status=status.HTTP_404_NOT_FOUND
            )

    @staticmethod
    def _redirect_to_frontend(frontend_url, project_id=None, success=False, message=None, error=None, **kwargs):
        """
        Build redirect URL to frontend with query parameters.

        Args:
            frontend_url: Base frontend URL
            project_id: Optional project ID to redirect to specific project page
            success: Boolean indicating success/failure
            message: Success message
            error: Error message
            **kwargs: Additional query parameters (workspace_id, workspace_name, etc.)

        Returns:
            HttpResponse redirect to frontend
        """
        # Build base URL
        if project_id:
            base_url = f"{frontend_url}/project/{project_id}"
        else:
            base_url = f"{frontend_url}/project"

        # Build query parameters
        params = {
            'slack_oauth': 'true',
            'success': 'true' if success else 'false',
        }

        if message:
            params['message'] = message
        if error:
            params['error'] = error

        # Add any additional parameters
        for key, value in kwargs.items():
            if value is not None:
                params[key] = value

        # Build full URL with query string
        redirect_url = f"{base_url}?{urlencode(params)}"
        logger.info(f"Redirecting to frontend: {redirect_url}")

        return redirect(redirect_url)

    @staticmethod
    def _generate_success_html(data: dict) -> str:
        """Generate HTML with postMessage for successful OAuth."""
        import json
        data_json = json.dumps(data)

        return f"""
        <!DOCTYPE html>
        <html>
        <head>
            <title>Slack Connected</title>
            <style>
                body {{
                    font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif;
                    display: flex;
                    align-items: center;
                    justify-content: center;
                    height: 100vh;
                    margin: 0;
                    background: linear-gradient(135deg, #667eea 0%, #764ba2 100%);
                    color: white;
                }}
                .container {{
                    text-align: center;
                    padding: 2rem;
                }}
                .success-icon {{
                    font-size: 4rem;
                    margin-bottom: 1rem;
                }}
                h1 {{
                    font-size: 2rem;
                    margin-bottom: 1rem;
                }}
                p {{
                    font-size: 1rem;
                    opacity: 0.9;
                }}
            </style>
        </head>
        <body>
            <div class="container">
                <div class="success-icon">✅</div>
                <h1>Slack Connected Successfully!</h1>
                <p>You can close this window now.</p>
            </div>
            <script>
                const data = {data_json};
                if (window.opener) {{
                    window.opener.postMessage(data, "*");
                    setTimeout(() => window.close(), 1000);
                }} else {{
                    console.log("No opener window found");
                }}
            </script>
        </body>
        </html>
        """

    @staticmethod
    def _generate_error_html(error_message: str) -> str:
        """Generate HTML with postMessage for OAuth error."""
        import json
        data = {"slack": "error", "error": error_message}
        data_json = json.dumps(data)

        return f"""
        <!DOCTYPE html>
        <html>
        <head>
            <title>Connection Error</title>
            <style>
                body {{
                    font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif;
                    display: flex;
                    align-items: center;
                    justify-content: center;
                    height: 100vh;
                    margin: 0;
                    background: linear-gradient(135deg, #f093fb 0%, #f5576c 100%);
                    color: white;
                }}
                .container {{
                    text-align: center;
                    padding: 2rem;
                    max-width: 500px;
                }}
                .error-icon {{
                    font-size: 4rem;
                    margin-bottom: 1rem;
                }}
                h1 {{
                    font-size: 2rem;
                    margin-bottom: 1rem;
                }}
                p {{
                    font-size: 1rem;
                    opacity: 0.9;
                    line-height: 1.5;
                }}
            </style>
        </head>
        <body>
            <div class="container">
                <div class="error-icon">❌</div>
                <h1>Connection Failed</h1>
                <p>{error_message}</p>
                <p style="margin-top: 1rem; font-size: 0.9rem;">You can close this window and try again.</p>
            </div>
            <script>
                const data = {data_json};
                if (window.opener) {{
                    window.opener.postMessage(data, "*");
                }}
            </script>
        </body>
        </html>
        """
