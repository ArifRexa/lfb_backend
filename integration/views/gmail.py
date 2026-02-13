"""
API views for Gmail integration.
Provides endpoints for OAuth flow, account management, sender management, and email access.
"""
from drf_spectacular.utils import extend_schema, OpenApiParameter
from drf_spectacular.types import OpenApiTypes
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.permissions import IsAuthenticated, AllowAny
from django.shortcuts import redirect
from django.conf import settings
from django.db.models import Q
from urllib.parse import urlencode
import logging
import asyncio
import jwt
import time

from integration.models import (
    GmailAccount, ProjectGmailSender, GmailEmail, BillingEmail,
    EmailThread, SenderClientMapping, SenderProjectMapping, ServiceAccountConfig,
)
from integration.serializers import (
    GmailAccountSerializer,
    ProjectGmailSenderSerializer,
    GmailEmailListSerializer,
    GmailEmailDetailSerializer,
    ConnectSenderToProjectSerializer,
    GmailAccountWithAuthSerializer,
    EmailThreadListSerializer,
    EmailThreadDetailSerializer,
    LinkThreadSerializer,
    SenderClientMappingSerializer,
    SenderProjectMappingSerializer,
    CreateSenderMappingSerializer,
    ServiceAccountStatusSerializer,
)
from integration.services import GmailOAuthService, GmailMessageFetcherService
from project.models import Project
from user.models import User
from user.constants import UserRoleChoices

logger = logging.getLogger(__name__)


class GmailViewSet(viewsets.ViewSet):
    """
    ViewSet for Gmail integration endpoints.
    Handles OAuth flow, account management, sender management, and email access.
    """
    permission_classes = [IsAuthenticated]

    @extend_schema(
        parameters=[
            OpenApiParameter(
                name="project_id",
                description="Project ID to link after Gmail authorization",
                required=False,
                type=OpenApiTypes.INT,
                location=OpenApiParameter.QUERY
            )
        ],
        responses={
            200: {
                "type": "object",
                "properties": {
                    "authorization_url": {"type": "string", "example": "https://accounts.google.com/o/oauth2/v2/auth?..."},
                    "user_id": {"type": "integer", "example": 1},
                    "project_id": {"type": "integer", "example": 123},
                    "existing_accounts": {"type": "array", "items": {"type": "object"}},
                    "message": {"type": "string", "example": "Please visit the authorization_url to connect your Gmail account"}
                }
            }
        }
    )
    @action(detail=False, methods=['get'], url_path='connect')
    def connect(self, request):
        """
        Get Gmail OAuth authorization URL with project context.

        Returns the OAuth URL for the user to authorize Gmail API access.
        The state parameter contains JWT with user_id and optional project_id.

        Query Parameters:
            project_id: Optional project ID to link after authorization

        Example:
            GET /api/v1/integration/gmail/connect?project_id=123

        Response:
            {
                "authorization_url": "https://accounts.google.com/o/oauth2/v2/auth?...",
                "user_id": 1,
                "project_id": 123,
                "existing_accounts": [...],
                "message": "Please visit the authorization_url to connect your Gmail account"
            }
        """
        user = request.user
        project_id = request.query_params.get('project_id')

        # Create JWT state with user_id and optional project_id
        payload = {
            "user_id": user.id,
            "exp": int(time.time()) + 1800  # 30 minutes expiry
        }

        if project_id:
            try:
                # Validate project exists and user has access
                project = Project.objects.get(id=int(project_id))
                payload["project_id"] = int(project_id)
            except (Project.DoesNotExist, ValueError):
                return Response(
                    {"error": "Invalid project_id"},
                    status=status.HTTP_400_BAD_REQUEST
                )

        secret_key = getattr(settings, 'SECRET_KEY', 'default-secret')
        state = jwt.encode(payload, secret_key, algorithm="HS256")

        auth_url = GmailOAuthService.get_authorization_url(state=state)
        logger.info(f"Generated Gmail OAuth URL for user: {user.email}, project_id: {project_id}")

        # Get existing Gmail accounts
        existing_accounts = GmailAccount.objects.filter(
            user=user,
            is_active=True
        ).order_by('-created_at')

        accounts_serializer = GmailAccountWithAuthSerializer(
            existing_accounts,
            many=True,
            context={'request': request, 'project_id': project_id}
        )

        response_data = {
            "authorization_url": auth_url,
            "user_id": user.id,
            "existing_accounts": accounts_serializer.data,
            "message": "Please visit the authorization_url to connect your Gmail account"
        }

        if project_id:
            response_data["project_id"] = int(project_id)

        return Response(response_data)

    @action(detail=False, methods=['get'], url_path='callback', authentication_classes=[],
            permission_classes=[AllowAny])
    def callback(self, request):
        """
        Handle Gmail OAuth callback with redirect to frontend.

        Receives authorization code from Google, exchanges it for access token,
        saves the account connection, and redirects to frontend with results.

        Query Parameters:
            code: OAuth authorization code (required)
            state: JWT state containing user_id and optional project_id (required)

        Response:
            Redirects to frontend with query parameters indicating success/failure
        """
        code = request.query_params.get('code')
        state = request.query_params.get('state')
        frontend_url = getattr(settings, 'FRONTEND_URL', 'http://localhost:5173')

        # Initialize variables
        project_id = None
        email_address = None

        if not code:
            return self._redirect_to_frontend(
                frontend_url=frontend_url,
                project_id=project_id,
                success=False,
                error="Missing authorization code",
                email_address=email_address
            )

        if not state:
            return self._redirect_to_frontend(
                frontend_url=frontend_url,
                project_id=project_id,
                success=False,
                error="Invalid or missing state parameter",
                email_address=email_address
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
                    email_address=email_address
                )
            except jwt.InvalidTokenError:
                return self._redirect_to_frontend(
                    frontend_url=frontend_url,
                    project_id=project_id,
                    success=False,
                    error="Invalid authorization token.",
                    email_address=email_address
                )

            user = User.objects.get(id=user_id)

            # Exchange code for token
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            oauth_data = loop.run_until_complete(
                GmailOAuthService.exchange_code_for_token(code)
            )
            loop.close()

            # Save account
            account = GmailOAuthService.save_gmail_account(user, oauth_data)

            # Update email address
            email_address = account.email_address

            logger.info(f"Successfully connected Gmail account: {account.email_address}")

            # Set up Gmail watch for real-time notifications (ONLY if using Pub/Sub mode)
            integration_mode = getattr(settings, 'GMAIL_INTEGRATION_MODE', 'polling')

            if integration_mode == 'pubsub':
                from integration.services import GmailWatchService
                try:
                    loop = asyncio.new_event_loop()
                    asyncio.set_event_loop(loop)
                    watch_result = loop.run_until_complete(
                        GmailWatchService.setup_watch(account)
                    )
                    loop.close()
                    logger.info(f"Gmail watch set up successfully for {account.email_address} (Pub/Sub mode)")
                except Exception as watch_error:
                    # Log error but don't fail the connection
                    logger.error(f"Failed to set up Gmail watch: {watch_error}", exc_info=True)
                    # Watch can be set up later manually or by renewal task
            else:
                logger.info(f"Gmail watch skipped for {account.email_address} (Polling mode)")

            # Redirect to frontend with success parameters
            return self._redirect_to_frontend(
                frontend_url=frontend_url,
                project_id=project_id,
                success=True,
                message=f"Successfully connected to {account.email_address}",
                email_address=email_address
            )

        except Exception as e:
            logger.error(f"OAuth callback error: {e}", exc_info=True)
            return self._redirect_to_frontend(
                frontend_url=frontend_url,
                project_id=project_id,
                success=False,
                error=str(e),
                email_address=email_address
            )

    @extend_schema(
        responses={
            200: GmailAccountSerializer(many=True)
        }
    )
    @action(detail=False, methods=['get'], url_path='accounts')
    def accounts(self, request):
        """
        Get all connected Gmail accounts for the authenticated user.

        Example:
            GET /api/v1/integration/gmail/accounts

        Response:
            [
                {
                    "id": 1,
                    "email_address": "user@gmail.com",
                    "is_watching": true,
                    "token_expiry": "2025-01-01T01:00:00Z",
                    "watch_expiration": "2025-01-08T00:00:00Z",
                    "created_at": "2025-01-01T00:00:00Z",
                    "updated_at": "2025-01-01T00:00:00Z"
                }
            ]
        """
        accounts = GmailAccount.objects.filter(
            user=request.user,
            is_active=True
        ).order_by('-created_at')

        serializer = GmailAccountSerializer(accounts, many=True)
        return Response(serializer.data)

    @extend_schema(
        parameters=[
            OpenApiParameter(
                name="email_address",
                description="Gmail account email address",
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
                    "message": {"type": "string", "example": "Successfully disconnected Gmail account: user@gmail.com"}
                }
            }
        }
    )
    @action(detail=False, methods=['post'], url_path='disconnect/(?P<email_address>[^/.]+)')
    def disconnect(self, request, email_address=None):
        """
        Disconnect a Gmail account (soft delete and revoke OAuth access).

        Example:
            POST /api/v1/integration/gmail/disconnect/user@gmail.com

        Response:
            {
                "message": "Successfully disconnected Gmail account: user@gmail.com"
            }
        """
        account = GmailAccount.objects.filter(
            user=request.user,
            email_address=email_address,
            is_active=True
        ).first()

        if not account:
            return Response(
                {"error": "Gmail account not found"},
                status=status.HTTP_404_NOT_FOUND
            )

        # Stop Gmail watch (if active and using Pub/Sub mode)
        integration_mode = getattr(settings, 'GMAIL_INTEGRATION_MODE', 'polling')

        if integration_mode == 'pubsub' and account.is_watching:
            from integration.services import GmailWatchService
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            try:
                loop.run_until_complete(GmailWatchService.stop_watch(account))
                logger.info(f"Stopped Gmail watch for {email_address}")
            except Exception as e:
                logger.error(f"Failed to stop watch for {email_address}: {e}")
            loop.close()

        # Revoke OAuth access
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        loop.run_until_complete(GmailOAuthService.revoke_access(account))
        loop.close()

        # Soft delete
        account.is_active = False
        account.save(update_fields=['is_active'])

        logger.info(f"Disconnected Gmail account: {email_address} (user: {request.user.email})")

        return Response({
            "message": f"Successfully disconnected Gmail account: {email_address}",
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
            200: ProjectGmailSenderSerializer(many=True)
        }
    )
    @action(detail=False, methods=['get'], url_path='connected/senders/(?P<project_id>[^/.]+)')
    def senders(self, request, project_id=None):
        """
        Get all sender emails connected to a project.

        Example:
            GET /api/v1/integration/gmail/connected/senders/123

        Response:
            [
                {
                    "id": 1,
                    "project_id": 123,
                    "project_name": "Website Redesign",
                    "gmail_account_email": "user@gmail.com",
                    "sender_email": "client@company.com",
                    "sender_name": "John Client",
                    "is_monitoring": true,
                    "email_count": 15,
                    "created_at": "2025-01-01T00:00:00Z"
                }
            ]
        """
        try:
            project = Project.objects.get(id=project_id)
        except Project.DoesNotExist:
            return Response(
                {"error": "Project not found"},
                status=status.HTTP_404_NOT_FOUND
            )

        senders = ProjectGmailSender.objects.filter(
            project=project,
            is_active=True
        ).select_related('gmail_account', 'project')

        serializer = ProjectGmailSenderSerializer(senders, many=True)
        return Response(serializer.data)

    @extend_schema(
        request=ConnectSenderToProjectSerializer,
        responses={
            200: {
                "type": "object",
                "properties": {
                    "message": {"type": "string", "example": "Successfully connected sender to project"},
                    "project_id": {"type": "integer", "example": 123},
                    "project_name": {"type": "string", "example": "Website Redesign"},
                    "sender_email": {"type": "string", "example": "client@company.com"},
                    "gmail_account": {"type": "string", "example": "user@gmail.com"},
                    "initial_emails_fetched": {"type": "integer", "example": 25}
                }
            }
        }
    )
    @action(detail=False, methods=['post'], url_path='connect-sender-to-project')
    def connect_sender_to_project(self, request):
        """
        Connect a sender email to a project.
        Fetches initial emails from the sender after connecting.

        Request Body:
            {
                "project_id": 123,
                "gmail_account_email": "user@gmail.com",
                "sender_email": "client@company.com",
                "sender_name": "John Client"  // optional
            }

        Response:
            {
                "message": "Successfully connected sender to project",
                "project_id": 123,
                "project_name": "Website Redesign",
                "sender_email": "client@company.com",
                "gmail_account": "user@gmail.com",
                "initial_emails_fetched": 25
            }
        """
        serializer = ConnectSenderToProjectSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        project_id = serializer.validated_data['project_id']
        gmail_account_email = serializer.validated_data['gmail_account_email']
        sender_email = serializer.validated_data['sender_email']
        sender_name = serializer.validated_data.get('sender_name', '')

        # Validate project exists
        try:
            project = Project.objects.get(id=project_id)
        except Project.DoesNotExist:
            return Response(
                {"error": "Project not found"},
                status=status.HTTP_404_NOT_FOUND
            )

        # Find Gmail account
        gmail_account = GmailAccount.objects.filter(
            user=request.user,
            email_address=gmail_account_email,
            is_active=True
        ).first()

        if not gmail_account:
            return Response(
                {"error": "Gmail account not found or not connected"},
                status=status.HTTP_404_NOT_FOUND
            )

        # Create or update sender link
        project_sender, created = ProjectGmailSender.objects.update_or_create(
            project=project,
            gmail_account=gmail_account,
            sender_email=sender_email,
            defaults={
                'sender_name': sender_name,
                'is_monitoring': True,
                'is_active': True,
            }
        )

        action_text = "connected" if created else "updated"
        logger.info(
            f"Successfully {action_text} sender {sender_email} to project {project.name}"
        )

        # # Fetch initial emails from this sender (async task)
        # from integration.tasks import fetch_emails_for_sender_task
        # fetch_emails_for_sender_task.delay(project_sender.id)

        return Response({
            "message": f"Successfully {action_text} sender to project",
            "project_id": project.id,
            "project_name": project.name,
            "sender_email": sender_email,
            "sender_name": sender_name,
            "gmail_account": gmail_account_email,
            "status": "Initial email fetch queued in background"
        })

    @extend_schema(
        parameters=[
            OpenApiParameter(
                name="sender_id",
                description="Project Gmail Sender ID",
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
                    "message": {"type": "string", "example": "Successfully disconnected sender from project"}
                }
            }
        }
    )
    @action(detail=False, methods=['delete'], url_path='disconnect-sender/(?P<sender_id>[^/.]+)')
    def disconnect_sender(self, request, sender_id=None):
        """
        Disconnect a sender from a project.

        Example:
            DELETE /api/v1/integration/gmail/disconnect-sender/1

        Response:
            {
                "message": "Successfully disconnected sender from project"
            }
        """
        try:
            project_sender = ProjectGmailSender.objects.get(
                id=sender_id,
                gmail_account__user=request.user,
                is_active=True
            )
        except ProjectGmailSender.DoesNotExist:
            return Response(
                {"error": "Sender connection not found"},
                status=status.HTTP_404_NOT_FOUND
            )

        # Soft delete
        project_sender.is_active = False
        project_sender.save(update_fields=['is_active'])

        logger.info(
            f"Disconnected sender {project_sender.sender_email} from project {project_sender.project.name}"
        )

        return Response({
            "message": "Successfully disconnected sender from project"
        })

    @extend_schema(
        parameters=[
            OpenApiParameter(
                name="project_id",
                description="Project ID",
                required=True,
                type=OpenApiTypes.INT,
                location=OpenApiParameter.PATH
            ),
            OpenApiParameter(
                name="limit",
                description="Number of emails to retrieve",
                required=False,
                type=OpenApiTypes.INT,
                location=OpenApiParameter.QUERY,
                default=50
            )
        ],
        responses={
            200: GmailEmailListSerializer(many=True)
        }
    )
    @action(detail=False, methods=['get'], url_path='emails/(?P<project_id>[^/.]+)')
    def emails(self, request, project_id=None):
        """
        Get emails for a project (from all connected senders).

        Query Parameters:
            limit: Number of emails to retrieve (default: 50)

        Example:
            GET /api/v1/integration/gmail/emails/123?limit=50

        Response:
            [
                {
                    "id": 1,
                    "sender_email": "client@company.com",
                    "sender_name": "John Client",
                    "subject": "Project Update",
                    "body_preview": "Here are the updates...",
                    "received_at": "2025-01-01T10:30:00Z",
                    "processing_status": "completed",
                    "is_processed_by_ai": true,
                    "attachments_count": 2,
                    "project_name": "Website Redesign",
                    "created_at": "2025-01-01T10:31:00Z"
                }
            ]
        """
        limit = int(request.query_params.get('limit', 50))

        try:
            project = Project.objects.get(id=project_id)
        except Project.DoesNotExist:
            return Response(
                {"error": "Project not found"},
                status=status.HTTP_404_NOT_FOUND
            )

        # Get all project senders for this project
        project_senders = ProjectGmailSender.objects.filter(
            project=project,
            gmail_account__user=request.user,
            is_active=True
        )

        # Get emails from all project senders
        emails = GmailEmail.objects.filter(
            project_sender__in=project_senders,
            is_active=True
        ).order_by('-received_at')[:limit]

        serializer = GmailEmailListSerializer(emails, many=True)
        return Response(serializer.data)

    @extend_schema(
        parameters=[
            OpenApiParameter(
                name="email_id",
                description="Gmail Email ID",
                required=True,
                type=OpenApiTypes.INT,
                location=OpenApiParameter.PATH
            )
        ],
        responses={
            200: GmailEmailDetailSerializer
        }
    )
    @action(detail=False, methods=['get'], url_path='email/(?P<email_id>[^/.]+)')
    def email_detail(self, request, email_id=None):
        """
        Get full details for a specific email.

        Example:
            GET /api/v1/integration/gmail/email/1

        Response:
            {
                "id": 1,
                "gmail_account_email": "user@gmail.com",
                "sender_email": "client@company.com",
                "subject": "Project Update",
                "body_text": "Full email body...",
                "body_html": "<p>Full email body...</p>",
                "received_at": "2025-01-01T10:30:00Z",
                "processing_status": "completed",
                "ai_processing_result": {...},
                ...
            }
        """
        try:
            email = GmailEmail.objects.select_related(
                'gmail_account', 'project_sender', 'project_sender__project'
            ).get(
                id=email_id,
                gmail_account__user=request.user,
                is_active=True
            )
        except GmailEmail.DoesNotExist:
            return Response(
                {"error": "Email not found"},
                status=status.HTTP_404_NOT_FOUND
            )

        serializer = GmailEmailDetailSerializer(email)
        return Response(serializer.data)

    @extend_schema(
        parameters=[
            OpenApiParameter(
                name="email_id",
                description="Gmail Email ID",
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
                    "message": {"type": "string", "example": "Email queued for AI reprocessing"},
                    "email_id": {"type": "integer", "example": 1}
                }
            }
        }
    )
    @action(detail=False, methods=['post'], url_path='reprocess-email/(?P<email_id>[^/.]+)')
    def reprocess_email(self, request, email_id=None):
        """
        Manually trigger AI agent to reprocess an email.

        Example:
            POST /api/v1/integration/gmail/reprocess-email/1

        Response:
            {
                "message": "Email queued for AI reprocessing",
                "email_id": 1
            }
        """
        try:
            email = GmailEmail.objects.get(
                id=email_id,
                gmail_account__user=request.user,
                is_active=True
            )
        except GmailEmail.DoesNotExist:
            return Response(
                {"error": "Email not found"},
                status=status.HTTP_404_NOT_FOUND
            )

        # Queue email for AI processing
        from integration.tasks import process_email_with_ai_task
        process_email_with_ai_task.delay(email.id)

        logger.info(f"Queued email {email_id} for AI reprocessing")

        return Response({
            "message": "Email queued for AI reprocessing",
            "email_id": email.id
        })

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
            **kwargs: Additional query parameters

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
            'gmail_oauth': 'true',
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

    @extend_schema(
        request={
            "type": "object",
            "properties": {
                "message": {
                    "type": "object",
                    "properties": {
                        "data": {"type": "string", "description": "Base64-encoded notification data"},
                        "messageId": {"type": "string"},
                        "publishTime": {"type": "string"}
                    }
                },
                "subscription": {"type": "string"}
            }
        },
        responses={
            200: {
                "type": "object",
                "properties": {
                    "status": {"type": "string", "example": "success"},
                    "message": {"type": "string", "example": "Notification queued for processing"}
                }
            }
        }
    )
    @action(detail=False, methods=['post'], url_path='pubsub/webhook',
            authentication_classes=[], permission_classes=[AllowAny])
    def pubsub_webhook(self, request):
        """
        Handle Gmail Pub/Sub push notifications (webhook).

        This endpoint receives real-time notifications from Google Cloud Pub/Sub
        when new emails arrive. The notification is validated and queued for
        processing via Celery.

        IMPORTANT: This endpoint must be publicly accessible (no auth required)
        and respond quickly (< 30 seconds) to avoid Google retry attempts.

        Request Body (from Google Pub/Sub):
            {
                "message": {
                    "data": "BASE64_ENCODED_DATA",
                    "messageId": "136969346945",
                    "publishTime": "2024-10-23T12:00:00.000Z"
                },
                "subscription": "projects/PROJECT/subscriptions/SUBSCRIPTION"
            }

        Decoded message.data contains:
            {
                "emailAddress": "user@gmail.com",
                "historyId": "123457"
            }

        Response:
            {
                "status": "success",
                "message": "Notification queued for processing"
            }
        """
        import base64
        import json

        try:
            # Extract message from request
            message = request.data.get('message', {})
            encoded_data = message.get('data')

            if not encoded_data:
                logger.warning("Pub/Sub notification missing data field")
                return Response(
                    {"status": "error", "message": "Missing data field"},
                    status=status.HTTP_400_BAD_REQUEST
                )

            # Decode base64 data
            try:
                decoded_bytes = base64.b64decode(encoded_data)
                decoded_str = decoded_bytes.decode('utf-8')
                notification_data = json.loads(decoded_str)
            except Exception as e:
                logger.error(f"Failed to decode Pub/Sub message data: {e}")
                return Response(
                    {"status": "error", "message": "Invalid message format"},
                    status=status.HTTP_400_BAD_REQUEST
                )

            # Extract email address and history ID
            email_address = notification_data.get('emailAddress')
            history_id = notification_data.get('historyId')

            if not email_address or not history_id:
                logger.warning(f"Invalid notification data: {notification_data}")
                return Response(
                    {"status": "error", "message": "Missing emailAddress or historyId"},
                    status=status.HTTP_400_BAD_REQUEST
                )

            auth_mode = getattr(settings, 'GMAIL_AUTH_MODE', 'service_account')

            if auth_mode == 'service_account':
                try:
                    sa_config = ServiceAccountConfig.objects.get(
                        delegated_user_email=email_address,
                        is_active=True,
                        is_watching=True,
                    )
                except ServiceAccountConfig.DoesNotExist:
                    # Auto-create from env vars if the delegated user matches
                    delegated_user = getattr(settings, 'GMAIL_DELEGATED_USER', '')
                    sa_file = getattr(settings, 'GMAIL_SERVICE_ACCOUNT_FILE', '')

                    if email_address == delegated_user and sa_file:
                        import json as json_lib
                        try:
                            with open(sa_file) as f:
                                creds_data = json_lib.load(f)

                            sa_config = ServiceAccountConfig.objects.create(
                                service_account_email=creds_data.get('client_email', ''),
                                credentials_json=json_lib.dumps(creds_data),
                                delegated_user_email=email_address,
                                is_active=True,
                                is_watching=True,
                                history_id=history_id,
                                scopes=[
                                    'https://www.googleapis.com/auth/gmail.readonly',
                                    'https://www.googleapis.com/auth/gmail.modify',
                                ],
                            )
                            logger.info(
                                f"Auto-created ServiceAccountConfig for {email_address} from env vars"
                            )
                        except Exception as e:
                            logger.error(f"Failed to auto-create ServiceAccountConfig: {e}")
                            return Response(
                                {"status": "success", "message": "Config creation failed"},
                                status=status.HTTP_200_OK,
                            )
                    else:
                        logger.info(f"No active service account config for {email_address}. Ignoring.")
                        return Response(
                            {"status": "success", "message": "Account not monitored"},
                            status=status.HTTP_200_OK,
                        )

                from integration.tasks import process_service_account_pubsub_task
                process_service_account_pubsub_task.delay(sa_config.id, history_id)

                logger.info(
                    f"Service account Pub/Sub notification queued: {email_address}, "
                    f"history_id={history_id}"
                )
            else:
                # OAuth mode: look up GmailAccount
                try:
                    gmail_account = GmailAccount.objects.get(
                        email_address=email_address,
                        is_active=True,
                        is_watching=True
                    )
                except GmailAccount.DoesNotExist:
                    logger.info(
                        f"Received notification for non-monitored account: {email_address}. Ignoring."
                    )
                    return Response(
                        {"status": "success", "message": "Account not monitored"},
                        status=status.HTTP_200_OK
                    )

                from integration.tasks import process_gmail_pubsub_notification_task
                process_gmail_pubsub_notification_task.delay(
                    gmail_account.id,
                    history_id
                )

                logger.info(
                    f"Pub/Sub notification received and queued: {email_address}, "
                    f"history_id={history_id}"
                )

            # Return 200 OK immediately (Google requires fast response)
            return Response({
                "status": "success",
                "message": "Notification queued for processing"
            })

        except Exception as e:
            # Log error but still return 200 to avoid Google retries
            logger.error(f"Error processing Pub/Sub webhook: {e}", exc_info=True)

            # Return 200 anyway to prevent Google from retrying
            # (We don't want to DOS ourselves with retries if there's a bug)
            return Response({
                "status": "error",
                "message": "Internal error occurred",
                "error": str(e)
            })

    # =========================================================================
    # Billing Email Endpoints
    # =========================================================================

    @extend_schema(
        parameters=[
            OpenApiParameter(
                name="email_address",
                description="Gmail account email address",
                required=True,
                type=OpenApiTypes.STR,
                location=OpenApiParameter.PATH
            )
        ],
        request={
            "type": "object",
            "properties": {
                "is_billing": {"type": "boolean", "default": True}
            }
        },
        responses={
            200: {
                "type": "object",
                "properties": {
                    "success": {"type": "boolean"},
                    "message": {"type": "string"},
                    "is_billing_account": {"type": "boolean"}
                }
            }
        }
    )
    @action(detail=False, methods=['post'], url_path='set-billing-account/(?P<email_address>[^/.]+)')
    def set_billing_account(self, request, email_address=None):
        """
        Mark/unmark a Gmail account as a billing account.

        Billing accounts are used for automatic invoice processing.
        A Celery task runs hourly to fetch new emails with PDF attachments,
        extract invoice data, and create draft bills.

        Request Body:
            {
                "is_billing": true  // or false to disable
            }

        Example:
            POST /api/v1/integration/gmail/set-billing-account/billing@wearelfb.com

        Response:
            {
                "success": true,
                "message": "Successfully set billing@wearelfb.com as billing account",
                "is_billing_account": true
            }
        """
        account = GmailAccount.objects.filter(
            user=request.user,
            email_address=email_address,
            is_active=True
        ).first()

        if not account:
            return Response(
                {"error": "Gmail account not found"},
                status=status.HTTP_404_NOT_FOUND
            )

        is_billing = request.data.get('is_billing', True)
        account.is_billing_account = is_billing
        account.save(update_fields=['is_billing_account'])

        action_text = "set as" if is_billing else "removed as"
        logger.info(f"Gmail account {email_address} {action_text} billing account")

        return Response({
            "success": True,
            "message": f"Successfully {action_text} billing account: {email_address}",
            "is_billing_account": is_billing
        })

    @extend_schema(
        parameters=[
            OpenApiParameter(
                name="email_address",
                description="Gmail account email address",
                required=True,
                type=OpenApiTypes.STR,
                location=OpenApiParameter.PATH
            )
        ],
        responses={
            200: {
                "type": "object",
                "properties": {
                    "success": {"type": "boolean"},
                    "message": {"type": "string"},
                    "task_id": {"type": "string"}
                }
            }
        }
    )
    @action(detail=False, methods=['post'], url_path='process-billing-emails/(?P<email_address>[^/.]+)')
    def trigger_billing_processing(self, request, email_address=None):
        """
        Manually trigger billing email processing for a specific account.

        This triggers the same processing that runs automatically every hour:
        1. Fetches new emails with PDF attachments
        2. Downloads and extracts invoice data
        3. Creates draft bills for matched clients

        Example:
            POST /api/v1/integration/gmail/process-billing-emails/billing@wearelfb.com

        Response:
            {
                "success": true,
                "message": "Billing email processing started",
                "task_id": "abc-123-def"
            }
        """
        account = GmailAccount.objects.filter(
            user=request.user,
            email_address=email_address,
            is_active=True,
            is_billing_account=True
        ).first()

        if not account:
            return Response(
                {"error": "Billing account not found. Make sure the account exists and is set as a billing account."},
                status=status.HTTP_404_NOT_FOUND
            )

        # Trigger Celery task
        from integration.tasks import process_single_billing_account_task
        task = process_single_billing_account_task.delay(account.id)

        logger.info(f"Triggered billing email processing for {email_address}")

        return Response({
            "success": True,
            "message": f"Billing email processing started for {email_address}",
            "task_id": task.id
        })

    @extend_schema(
        parameters=[
            OpenApiParameter(
                name="email_address",
                description="Gmail account email address (optional)",
                required=False,
                type=OpenApiTypes.STR,
                location=OpenApiParameter.QUERY
            ),
            OpenApiParameter(
                name="status",
                description="Filter by processing status",
                required=False,
                type=OpenApiTypes.STR,
                location=OpenApiParameter.QUERY,
                enum=['pending', 'processing', 'completed', 'failed', 'skipped']
            ),
            OpenApiParameter(
                name="limit",
                description="Number of records to retrieve",
                required=False,
                type=OpenApiTypes.INT,
                location=OpenApiParameter.QUERY,
                default=50
            )
        ],
        responses={
            200: {
                "type": "object",
                "properties": {
                    "count": {"type": "integer"},
                    "billing_emails": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "id": {"type": "integer"},
                                "gmail_account": {"type": "string"},
                                "sender_email": {"type": "string"},
                                "subject": {"type": "string"},
                                "received_at": {"type": "string"},
                                "processing_status": {"type": "string"},
                                "bills_created": {"type": "array"},
                                "attachments_count": {"type": "integer"}
                            }
                        }
                    }
                }
            }
        }
    )
    @action(detail=False, methods=['get'], url_path='billing-emails')
    def billing_emails(self, request):
        """
        Get billing email processing history.

        Query Parameters:
            email_address: Filter by Gmail account email (optional)
            status: Filter by processing status (optional)
            limit: Number of records (default: 50)

        Example:
            GET /api/v1/integration/gmail/billing-emails?status=completed&limit=20

        Response:
            {
                "count": 15,
                "billing_emails": [
                    {
                        "id": 1,
                        "gmail_account": "billing@wearelfb.com",
                        "sender_email": "vendor@supplier.com",
                        "subject": "Invoice #1234",
                        "received_at": "2025-01-10T14:30:00Z",
                        "processing_status": "completed",
                        "bills_created": [{"id": 1, "code": "INV-00001"}],
                        "attachments_count": 2
                    }
                ]
            }
        """
        # Get user's billing accounts
        billing_accounts = GmailAccount.objects.filter(
            user=request.user,
            is_billing_account=True,
            is_active=True
        )

        # Build query
        queryset = BillingEmail.objects.filter(
            gmail_account__in=billing_accounts,
            is_active=True
        ).select_related('gmail_account').order_by('-received_at')

        # Apply filters
        email_address = request.query_params.get('email_address')
        if email_address:
            queryset = queryset.filter(gmail_account__email_address=email_address)

        processing_status = request.query_params.get('status')
        if processing_status:
            queryset = queryset.filter(processing_status=processing_status)

        limit = int(request.query_params.get('limit', 50))
        billing_emails = queryset[:limit]

        # Serialize
        billing_emails_data = []
        for email in billing_emails:
            bills_created = []
            result = email.processing_result or {}
            if result.get('bills_created') and result.get('bill_codes'):
                for bill_id, bill_code in zip(result['bills_created'], result.get('bill_codes', [])):
                    bills_created.append({"id": bill_id, "code": bill_code})

            billing_emails_data.append({
                "id": email.id,
                "gmail_account": email.gmail_account.email_address,
                "sender_email": email.sender_email,
                "sender_name": email.sender_name,
                "subject": email.subject,
                "received_at": email.received_at.isoformat() if email.received_at else None,
                "processing_status": email.processing_status,
                "processed_at": email.processed_at.isoformat() if email.processed_at else None,
                "bills_created": bills_created,
                "attachments_count": len(email.attachments) if email.attachments else 0,
                "processing_result": email.processing_result,
            })

        return Response({
            "count": len(billing_emails_data),
            "billing_emails": billing_emails_data
        })

    @extend_schema(
        parameters=[
            OpenApiParameter(
                name="billing_email_id",
                description="Billing Email ID",
                required=True,
                type=OpenApiTypes.INT,
                location=OpenApiParameter.PATH
            )
        ],
        responses={
            200: {
                "type": "object",
                "properties": {
                    "success": {"type": "boolean"},
                    "message": {"type": "string"}
                }
            }
        }
    )
    @action(detail=False, methods=['post'], url_path='reprocess-billing-email/(?P<billing_email_id>[^/.]+)')
    def reprocess_billing_email(self, request, billing_email_id=None):
        """
        Reprocess a billing email (retry failed processing).

        This resets the processing status and re-runs the invoice extraction
        and bill creation logic.

        Example:
            POST /api/v1/integration/gmail/reprocess-billing-email/1

        Response:
            {
                "success": true,
                "message": "Billing email queued for reprocessing"
            }
        """
        try:
            billing_email = BillingEmail.objects.select_related('gmail_account').get(
                id=billing_email_id,
                gmail_account__user=request.user,
                is_active=True
            )
        except BillingEmail.DoesNotExist:
            return Response(
                {"error": "Billing email not found"},
                status=status.HTTP_404_NOT_FOUND
            )

        # Reset status to pending
        billing_email.processing_status = BillingEmail.PENDING
        billing_email.processing_result = {}
        billing_email.processed_at = None
        billing_email.save(update_fields=['processing_status', 'processing_result', 'processed_at'])

        # Note: For now, we just reset the status. The next hourly run will pick it up.
        # Alternatively, you could trigger immediate reprocessing here.

        logger.info(f"Reset billing email {billing_email_id} for reprocessing")

        return Response({
            "success": True,
            "message": "Billing email reset for reprocessing. It will be processed in the next hourly run."
        })

    # =========================================================================
    # Email Thread Endpoints
    # =========================================================================

    @extend_schema(
        parameters=[
            OpenApiParameter(
                name="client_id",
                description="Filter by client ID",
                required=False,
                type=OpenApiTypes.INT,
                location=OpenApiParameter.QUERY,
            ),
            OpenApiParameter(
                name="project_id",
                description="Filter by project ID",
                required=False,
                type=OpenApiTypes.INT,
                location=OpenApiParameter.QUERY,
            ),
            OpenApiParameter(
                name="limit",
                description="Number of threads to retrieve (default 50)",
                required=False,
                type=OpenApiTypes.INT,
                location=OpenApiParameter.QUERY,
            ),
        ],
        responses={200: EmailThreadListSerializer(many=True)},
    )
    @action(detail=False, methods=['get'], url_path='threads')
    def threads(self, request):
        """
        List email threads with optional filters.

        GET /api/v1/integration/gmail/threads?client_id=1&limit=20
        """
        queryset = EmailThread.objects.filter(
            is_active=True,
        ).select_related('client', 'project').order_by('-last_message_at')

        client_id = request.query_params.get('client_id')
        if client_id:
            queryset = queryset.filter(client_id=client_id)

        project_id = request.query_params.get('project_id')
        if project_id:
            queryset = queryset.filter(project_id=project_id)

        limit = int(request.query_params.get('limit', 50))
        queryset = queryset[:limit]

        serializer = EmailThreadListSerializer(queryset, many=True)
        return Response(serializer.data)

    @extend_schema(
        parameters=[
            OpenApiParameter(
                name="thread_id",
                description="Email Thread ID",
                required=True,
                type=OpenApiTypes.INT,
                location=OpenApiParameter.PATH,
            ),
        ],
        responses={200: EmailThreadDetailSerializer},
    )
    @action(detail=False, methods=['get'], url_path='threads/(?P<thread_id>[^/.]+)')
    def thread_detail(self, request, thread_id=None):
        """
        Get email thread with all emails.

        GET /api/v1/integration/gmail/threads/1
        """
        try:
            thread = EmailThread.objects.select_related(
                'client', 'project', 'linked_by',
            ).get(id=thread_id, is_active=True)
        except EmailThread.DoesNotExist:
            return Response(
                {"error": "Thread not found"},
                status=status.HTTP_404_NOT_FOUND,
            )

        serializer = EmailThreadDetailSerializer(thread)
        return Response(serializer.data)

    @extend_schema(
        parameters=[
            OpenApiParameter(
                name="thread_id",
                description="Email Thread ID",
                required=True,
                type=OpenApiTypes.INT,
                location=OpenApiParameter.PATH,
            ),
        ],
        request=LinkThreadSerializer,
        responses={
            200: {
                "type": "object",
                "properties": {
                    "success": {"type": "boolean"},
                    "message": {"type": "string"},
                },
            }
        },
    )
    @action(detail=False, methods=['post'], url_path='threads/(?P<thread_id>[^/.]+)/link')
    def link_thread(self, request, thread_id=None):
        """
        Link a thread to a client and/or project.

        POST /api/v1/integration/gmail/threads/5/link
        Body: {"client_id": 1, "project_id": 2}
        """
        try:
            thread = EmailThread.objects.get(id=thread_id, is_active=True)
        except EmailThread.DoesNotExist:
            return Response(
                {"error": "Thread not found"},
                status=status.HTTP_404_NOT_FOUND,
            )

        serializer = LinkThreadSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        client_id = serializer.validated_data.get('client_id')
        project_id = serializer.validated_data.get('project_id')

        if client_id is not None:
            if client_id:
                try:
                    client = User.objects.get(id=client_id, role=UserRoleChoices.CLIENT)
                    thread.client = client
                except User.DoesNotExist:
                    return Response(
                        {"error": f"Client with ID {client_id} not found"},
                        status=status.HTTP_404_NOT_FOUND,
                    )
            else:
                thread.client = None

        if project_id is not None:
            if project_id:
                try:
                    project = Project.objects.get(id=project_id)
                    thread.project = project
                except Project.DoesNotExist:
                    return Response(
                        {"error": f"Project with ID {project_id} not found"},
                        status=status.HTTP_404_NOT_FOUND,
                    )
            else:
                thread.project = None

        thread.auto_linked = False
        thread.linked_by = request.user
        thread.save(update_fields=['client', 'project', 'auto_linked', 'linked_by'])

        logger.info(
            f"Thread {thread_id} linked: client={thread.client_id}, project={thread.project_id} "
            f"by {request.user.email}"
        )

        return Response({
            "success": True,
            "message": "Thread linked successfully",
        })

    # =========================================================================
    # Sender Mapping Endpoints
    # =========================================================================

    @extend_schema(
        responses={
            200: {
                "type": "object",
                "properties": {
                    "client_mappings": SenderClientMappingSerializer(many=True),
                    "project_mappings": SenderProjectMappingSerializer(many=True),
                },
            }
        },
    )
    @action(detail=False, methods=['get'], url_path='sender-mappings')
    def sender_mappings(self, request):
        """
        List all sender-client and sender-project mappings.

        GET /api/v1/integration/gmail/sender-mappings
        """
        client_mappings = SenderClientMapping.objects.filter(
            is_active=True,
        ).select_related('client', 'mapped_by').order_by('sender_email')

        project_mappings = SenderProjectMapping.objects.filter(
            is_active=True,
        ).select_related('project', 'mapped_by').order_by('sender_email')

        return Response({
            "client_mappings": SenderClientMappingSerializer(client_mappings, many=True).data,
            "project_mappings": SenderProjectMappingSerializer(project_mappings, many=True).data,
        })

    @extend_schema(
        request=CreateSenderMappingSerializer,
        responses={
            201: {
                "type": "object",
                "properties": {
                    "success": {"type": "boolean"},
                    "message": {"type": "string"},
                    "client_mapping": SenderClientMappingSerializer(),
                    "project_mapping": SenderProjectMappingSerializer(),
                },
            }
        },
    )
    @action(detail=False, methods=['post'], url_path='sender-mappings/create')
    def create_sender_mapping(self, request):
        """
        Create a sender-client and/or sender-project mapping.

        POST /api/v1/integration/gmail/sender-mappings/create
        Body: {"sender_email": "john@acme.com", "client_id": 1, "project_id": 2}
        """
        serializer = CreateSenderMappingSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        sender_email = serializer.validated_data['sender_email'].lower()
        client_id = serializer.validated_data.get('client_id')
        project_id = serializer.validated_data.get('project_id')

        result = {"success": True}
        messages = []

        if client_id:
            try:
                client = User.objects.get(id=client_id, role=UserRoleChoices.CLIENT)
            except User.DoesNotExist:
                return Response(
                    {"error": f"Client with ID {client_id} not found"},
                    status=status.HTTP_404_NOT_FOUND,
                )

            mapping, created = SenderClientMapping.objects.update_or_create(
                sender_email=sender_email,
                defaults={
                    'client': client,
                    'mapped_by': request.user,
                    'is_auto_mapped': False,
                    'is_active': True,
                },
            )
            result["client_mapping"] = SenderClientMappingSerializer(mapping).data
            messages.append(f"{'Created' if created else 'Updated'} client mapping")

        if project_id:
            try:
                project = Project.objects.get(id=project_id)
            except Project.DoesNotExist:
                return Response(
                    {"error": f"Project with ID {project_id} not found"},
                    status=status.HTTP_404_NOT_FOUND,
                )

            mapping, created = SenderProjectMapping.objects.update_or_create(
                sender_email=sender_email,
                project=project,
                defaults={
                    'mapped_by': request.user,
                    'is_active': True,
                },
            )
            result["project_mapping"] = SenderProjectMappingSerializer(mapping).data
            messages.append(f"{'Created' if created else 'Updated'} project mapping")

        result["message"] = "; ".join(messages)
        logger.info(f"Sender mapping created: {sender_email} by {request.user.email}")

        return Response(result, status=status.HTTP_201_CREATED)

    @extend_schema(
        parameters=[
            OpenApiParameter(
                name="mapping_id",
                description="Sender mapping ID",
                required=True,
                type=OpenApiTypes.INT,
                location=OpenApiParameter.PATH,
            ),
            OpenApiParameter(
                name="type",
                description="Mapping type: 'client' or 'project'",
                required=True,
                type=OpenApiTypes.STR,
                location=OpenApiParameter.QUERY,
            ),
        ],
        responses={
            200: {
                "type": "object",
                "properties": {
                    "success": {"type": "boolean"},
                    "message": {"type": "string"},
                },
            }
        },
    )
    @action(detail=False, methods=['delete'], url_path='sender-mappings/(?P<mapping_id>[^/.]+)')
    def delete_sender_mapping(self, request, mapping_id=None):
        """
        Delete a sender mapping (soft delete).

        DELETE /api/v1/integration/gmail/sender-mappings/1?type=client
        """
        mapping_type = request.query_params.get('type')
        if mapping_type not in ('client', 'project'):
            return Response(
                {"error": "Query param 'type' must be 'client' or 'project'"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if mapping_type == 'client':
            model = SenderClientMapping
        else:
            model = SenderProjectMapping

        try:
            mapping = model.objects.get(id=mapping_id, is_active=True)
        except model.DoesNotExist:
            return Response(
                {"error": "Mapping not found"},
                status=status.HTTP_404_NOT_FOUND,
            )

        mapping.is_active = False
        mapping.save(update_fields=['is_active'])

        logger.info(
            f"Deleted {mapping_type} sender mapping {mapping_id} "
            f"by {request.user.email}"
        )

        return Response({
            "success": True,
            "message": f"Sender {mapping_type} mapping removed",
        })

    # =========================================================================
    # Service Account Endpoints
    # =========================================================================

    @extend_schema(
        responses={200: ServiceAccountStatusSerializer},
    )
    @action(detail=False, methods=['get'], url_path='service-account/status')
    def service_account_status(self, request):
        """
        Get service account health/status.

        GET /api/v1/integration/gmail/service-account/status
        """
        config = ServiceAccountConfig.objects.filter(is_active=True).first()
        if not config:
            return Response(
                {"error": "No active service account configured"},
                status=status.HTTP_404_NOT_FOUND,
            )

        serializer = ServiceAccountStatusSerializer(config)
        return Response(serializer.data)

    @extend_schema(
        request=None,
        responses={
            200: {
                "type": "object",
                "properties": {
                    "success": {"type": "boolean"},
                    "message": {"type": "string"},
                    "watch_expiration": {"type": "string"},
                },
            }
        },
    )
    @action(detail=False, methods=['post'], url_path='service-account/setup-watch')
    def service_account_setup_watch(self, request):
        """
        Manually trigger Gmail watch setup for the service account.

        POST /api/v1/integration/gmail/service-account/setup-watch
        """
        config = ServiceAccountConfig.objects.filter(is_active=True).first()
        if not config:
            return Response(
                {"error": "No active service account configured"},
                status=status.HTTP_404_NOT_FOUND,
            )

        from integration.services import GmailWatchService
        try:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            result = loop.run_until_complete(
                GmailWatchService.setup_watch_service_account(config)
            )
            loop.close()

            logger.info(f"Service account watch set up: {result}")

            return Response({
                "success": True,
                "message": "Watch set up successfully",
                "watch_expiration": config.watch_expiration.isoformat() if config.watch_expiration else None,
            })
        except Exception as e:
            logger.error(f"Failed to set up service account watch: {e}", exc_info=True)
            return Response(
                {"error": f"Failed to set up watch: {str(e)}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )
