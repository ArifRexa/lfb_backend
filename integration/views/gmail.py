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

from integration.models import GmailAccount, ProjectGmailSender, GmailEmail
from integration.serializers import (
    GmailAccountSerializer,
    ProjectGmailSenderSerializer,
    GmailEmailListSerializer,
    GmailEmailDetailSerializer,
    ConnectSenderToProjectSerializer,
    GmailAccountWithAuthSerializer,
)
from integration.services import GmailOAuthService, GmailMessageFetcherService
from project.models import Project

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
                # Add project ownership/access validation here if needed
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
    @action(detail=False, methods=['get'], url_path='senders/(?P<project_id>[^/.]+)')
    def senders(self, request, project_id=None):
        """
        Get all sender emails connected to a project.

        Example:
            GET /api/v1/integration/gmail/senders/123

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
            }
        )

        action_text = "connected" if created else "updated"
        logger.info(
            f"Successfully {action_text} sender {sender_email} to project {project.name}"
        )

        # Fetch initial emails from this sender (async task)
        from integration.tasks import fetch_emails_for_sender_task
        fetch_emails_for_sender_task.delay(project_sender.id)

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
            base_url = f"{frontend_url}/pm/pipeline/project/{project_id}"
        else:
            base_url = f"{frontend_url}/pm/pipeline"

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
