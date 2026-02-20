"""
API views for Gmail integration.
Provides endpoints for OAuth flow, account management, sender management, and email access.
"""

import base64
import json

from drf_spectacular.utils import extend_schema, extend_schema_view, OpenApiParameter, inline_serializer
from drf_spectacular.types import OpenApiTypes
from rest_framework import serializers, status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.permissions import IsAuthenticated, AllowAny
from django.shortcuts import redirect
from django.conf import settings
from django.db.models import Q
from urllib.parse import urlencode
import logging
import jwt
import time
from asgiref.sync import async_to_sync

from integration.models import (
    GmailAccount,
    GmailEmail,
    BillingEmail,
    ProcessingStatus,
    EmailThread,
    SenderClientMapping,
    SenderProjectMapping,
    ServiceAccountConfig,
)
from integration.serializers import (
    GmailAccountSerializer,
    GmailEmailListSerializer,
    GmailEmailDetailSerializer,
    GmailAccountWithAuthSerializer,
    EmailThreadListSerializer,
    EmailThreadDetailSerializer,
    LinkThreadSerializer,
    SenderClientMappingSerializer,
    SenderProjectMappingSerializer,
    CreateSenderMappingSerializer,
    ServiceAccountStatusSerializer,
)
from integration.services import (
    GmailOAuthService,
    GmailMessageFetcherService,
    GmailWatchService,
)
from project.models import Project
from user.models import User
from user.constants import UserRoleChoices

from integration.tasks import (
    process_service_account_pubsub_task,
    process_gmail_pubsub_notification_task,
)


logger = logging.getLogger(__name__)


@extend_schema_view()
class GmailViewSet(viewsets.GenericViewSet):
    """
    ViewSet for Gmail integration endpoints.
    Handles OAuth flow, account management, sender management, and email access.
    """

    permission_classes = [IsAuthenticated]
    serializer_class = serializers.Serializer

    @extend_schema(
        parameters=[
            OpenApiParameter(
                name="project_id",
                description="Project ID to link after Gmail authorization",
                required=False,
                type=OpenApiTypes.INT,
                location=OpenApiParameter.QUERY,
            )
        ],
        responses={
            200: {
                "type": "object",
                "properties": {
                    "authorization_url": {
                        "type": "string",
                        "example": "https://accounts.google.com/o/oauth2/v2/auth?...",
                    },
                    "user_id": {"type": "integer", "example": 1},
                    "project_id": {"type": "integer", "example": 123},
                    "existing_accounts": {"type": "array", "items": {"type": "object"}},
                    "message": {
                        "type": "string",
                        "example": "Please visit the authorization_url to connect your Gmail account",
                    },
                },
            }
        },
    )
    @action(detail=False, methods=["get"], url_path="connect")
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
        project_id = request.query_params.get("project_id")

        # Create JWT state with user_id and optional project_id
        payload = {"user_id": user.id, "exp": int(time.time()) + 1800}

        if project_id:
            try:
                # Validate project exists and user has access
                project = Project.objects.get(id=int(project_id))
                payload["project_id"] = int(project_id)
            except (Project.DoesNotExist, ValueError):
                return Response(
                    {"error": "Invalid project_id"}, status=status.HTTP_400_BAD_REQUEST
                )

        secret_key = getattr(settings, "SECRET_KEY", "default-secret")
        state = jwt.encode(payload, secret_key, algorithm="HS256")

        auth_url = GmailOAuthService.get_authorization_url(state=state)
        logger.info(
            f"Generated Gmail OAuth URL for user: {user.email}, project_id: {project_id}"
        )

        # Get existing Gmail accounts
        existing_accounts = GmailAccount.objects.filter(
            user=user, is_active=True
        ).order_by("-created_at")

        accounts_serializer = GmailAccountWithAuthSerializer(
            existing_accounts,
            many=True,
            context={"request": request, "project_id": project_id},
        )

        response_data = {
            "authorization_url": auth_url,
            "user_id": user.id,
            "existing_accounts": accounts_serializer.data,
            "message": "Please visit the authorization_url to connect your Gmail account",
        }

        if project_id:
            response_data["project_id"] = int(project_id)

        return Response(response_data)

    @action(
        detail=False,
        methods=["get"],
        url_path="callback",
        authentication_classes=[],
        permission_classes=[AllowAny],
    )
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
        code = request.query_params.get("code")
        state = request.query_params.get("state")
        frontend_url = getattr(settings, "FRONTEND_URL", "http://localhost:5173")

        # Initialize variables
        project_id = None
        email_address = None

        if not code:
            return self._redirect_to_frontend(
                frontend_url=frontend_url,
                project_id=project_id,
                success=False,
                error="Missing authorization code",
                email_address=email_address,
            )

        if not state:
            return self._redirect_to_frontend(
                frontend_url=frontend_url,
                project_id=project_id,
                success=False,
                error="Invalid or missing state parameter",
                email_address=email_address,
            )

        try:
            # Decode JWT state
            secret_key = getattr(settings, "SECRET_KEY", "default-secret")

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
                    email_address=email_address,
                )
            except jwt.InvalidTokenError:
                return self._redirect_to_frontend(
                    frontend_url=frontend_url,
                    project_id=project_id,
                    success=False,
                    error="Invalid authorization token.",
                    email_address=email_address,
                )

            user = User.objects.get(id=user_id)

            # Exchange code for token
            oauth_data = async_to_sync(GmailOAuthService.exchange_code_for_token)(code)

            # Save account
            account = GmailOAuthService.save_gmail_account(user, oauth_data)

            # Update email address
            email_address = account.email_address

            logger.info(
                f"Successfully connected Gmail account: {account.email_address}"
            )

            # Set up Gmail watch for real-time notifications (ONLY if using Pub/Sub mode)
            integration_mode = getattr(settings, "GMAIL_INTEGRATION_MODE", "polling")

            if integration_mode == "pubsub":
                from integration.services import GmailWatchService

                try:
                    watch_result = async_to_sync(GmailWatchService.setup_watch)(account)
                    logger.info(
                        f"Gmail watch set up successfully for {account.email_address} (Pub/Sub mode)"
                    )
                except Exception as watch_error:
                    logger.error(
                        f"Failed to set up Gmail watch: {watch_error}", exc_info=True
                    )
            else:
                logger.info(
                    f"Gmail watch skipped for {account.email_address} (Polling mode)"
                )

            # Redirect to frontend with success parameters
            return self._redirect_to_frontend(
                frontend_url=frontend_url,
                project_id=project_id,
                success=True,
                message=f"Successfully connected to {account.email_address}",
                email_address=email_address,
            )

        except Exception as e:
            logger.error(f"OAuth callback error: {e}", exc_info=True)
            return self._redirect_to_frontend(
                frontend_url=frontend_url,
                project_id=project_id,
                success=False,
                error=str(e),
                email_address=email_address,
            )

    @extend_schema(responses={200: GmailAccountSerializer(many=True)})
    @action(detail=False, methods=["get"], url_path="accounts")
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
            Q(user=request.user) | Q(is_service_account=True), is_active=True
        ).order_by("-created_at")

        serializer = GmailAccountSerializer(accounts, many=True)
        return Response(serializer.data)

    @extend_schema(
        parameters=[
            OpenApiParameter(
                name="email_address",
                description="Gmail account email address",
                required=True,
                type=OpenApiTypes.STR,
                location=OpenApiParameter.PATH,
            )
        ],
        request=None,
        responses={
            200: {
                "type": "object",
                "properties": {
                    "message": {
                        "type": "string",
                        "example": "Successfully disconnected Gmail account: user@gmail.com",
                    }
                },
            }
        },
    )
    @action(
        detail=False, methods=["post"], url_path="disconnect/(?P<email_address>[^/.]+)"
    )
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
            user=request.user, email_address=email_address, is_active=True
        ).first()

        if not account:
            return Response(
                {"error": "Gmail account not found"}, status=status.HTTP_404_NOT_FOUND
            )

        # Stop Gmail watch (if active and using Pub/Sub mode)
        integration_mode = getattr(settings, "GMAIL_INTEGRATION_MODE", "polling")

        if integration_mode == "pubsub" and account.is_watching:
            from integration.services import GmailWatchService

            try:
                async_to_sync(GmailWatchService.stop_watch)(account)
                logger.info(f"Stopped Gmail watch for {email_address}")
            except Exception as e:
                logger.error(f"Failed to stop watch for {email_address}: {e}")

        # Revoke OAuth access
        async_to_sync(GmailOAuthService.revoke_access)(account)

        # Soft delete
        account.is_active = False
        account.save(update_fields=["is_active"])

        logger.info(
            f"Disconnected Gmail account: {email_address} (user: {request.user.email})"
        )

        return Response(
            {
                "message": f"Successfully disconnected Gmail account: {email_address}",
            }
        )

    @extend_schema(
        parameters=[
            OpenApiParameter(
                name="project_id",
                description="Project ID",
                required=True,
                type=OpenApiTypes.INT,
                location=OpenApiParameter.PATH,
            )
        ],
        responses={200: SenderProjectMappingSerializer(many=True)},
    )
    @action(
        detail=False,
        methods=["get"],
        url_path="connected/senders/(?P<project_id>[^/.]+)",
    )
    def senders(self, request, project_id=None):
        """
        Get all sender-project mappings for a project.

        Example:
            GET /api/v1/integration/gmail/connected/senders/123

        Response:
            [
                {
                    "id": 1,
                    "sender_email": "client@company.com",
                    "project": 123,
                    "project_name": "Website Redesign",
                    "mapped_by": 1,
                    "mapped_by_email": "admin@company.com",
                    "created_at": "2025-01-01T00:00:00Z"
                }
            ]
        """
        try:
            project = Project.objects.get(id=project_id)
        except Project.DoesNotExist:
            return Response(
                {"error": "Project not found"}, status=status.HTTP_404_NOT_FOUND
            )

        mappings = SenderProjectMapping.objects.filter(
            project=project, is_active=True
        ).select_related("project", "mapped_by")

        serializer = SenderProjectMappingSerializer(mappings, many=True)
        return Response(serializer.data)

    @extend_schema(
        parameters=[
            OpenApiParameter(
                name="project_id",
                description="Project ID",
                required=True,
                type=OpenApiTypes.INT,
                location=OpenApiParameter.PATH,
            ),
            OpenApiParameter(
                name="limit",
                description="Number of emails to retrieve",
                required=False,
                type=OpenApiTypes.INT,
                location=OpenApiParameter.QUERY,
                default=50,
            ),
        ],
        responses={200: GmailEmailListSerializer(many=True)},
    )
    @action(detail=False, methods=["get"], url_path="emails/(?P<project_id>[^/.]+)")
    def emails(self, request, project_id=None):
        """
        Get emails for a project (directly linked via GmailEmail.project).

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
        limit = int(request.query_params.get("limit", 50))

        try:
            project = Project.objects.get(id=project_id)
        except Project.DoesNotExist:
            return Response(
                {"error": "Project not found"}, status=status.HTTP_404_NOT_FOUND
            )

        # Get emails directly linked to this project
        emails = GmailEmail.objects.filter(project=project, is_active=True).order_by(
            "-received_at"
        )[:limit]

        serializer = GmailEmailListSerializer(emails, many=True)
        return Response(serializer.data)

    @extend_schema(
        parameters=[
            OpenApiParameter(
                name="email_id",
                description="Gmail Email ID",
                required=True,
                type=OpenApiTypes.INT,
                location=OpenApiParameter.PATH,
            )
        ],
        responses={200: GmailEmailDetailSerializer},
    )
    @action(detail=False, methods=["get"], url_path="email/(?P<email_id>[^/.]+)")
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
            email = GmailEmail.objects.select_related("gmail_account", "project").get(
                id=email_id, gmail_account__user=request.user, is_active=True
            )
        except GmailEmail.DoesNotExist:
            return Response(
                {"error": "Email not found"}, status=status.HTTP_404_NOT_FOUND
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
                location=OpenApiParameter.PATH,
            )
        ],
        request=None,
        responses={
            200: {
                "type": "object",
                "properties": {
                    "message": {
                        "type": "string",
                        "example": "Email queued for AI reprocessing",
                    },
                    "email_id": {"type": "integer", "example": 1},
                },
            }
        },
    )
    @action(
        detail=False, methods=["post"], url_path="reprocess-email/(?P<email_id>[^/.]+)"
    )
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
                id=email_id, gmail_account__user=request.user, is_active=True
            )
        except GmailEmail.DoesNotExist:
            return Response(
                {"error": "Email not found"}, status=status.HTTP_404_NOT_FOUND
            )

        # Queue email for AI processing
        from integration.tasks import process_email_with_ai_task

        process_email_with_ai_task.delay(email.id)

        logger.info(f"Queued email {email_id} for AI reprocessing")

        return Response(
            {"message": "Email queued for AI reprocessing", "email_id": email.id}
        )

    @staticmethod
    def _trigger_sender_backfill(
        sender_email: str, gmail_account_id=None, request_user=None
    ) -> str:
        """
        Trigger a historical email backfill for the given sender, using the specified
        Gmail account (service or OAuth). Falls back to auto-detection when no account is given.

        Returns a human-readable status string included in the API response.
        """
        # Resolve which GmailAccount to use
        gmail_account = None
        if gmail_account_id:
            gmail_account = GmailAccount.objects.filter(
                id=gmail_account_id,
                is_active=True,
            ).first()

        if gmail_account is None:
            # Auto-detect: prefer service account when GMAIL_AUTH_MODE is set, else user OAuth
            auth_mode = getattr(settings, "GMAIL_AUTH_MODE", "oauth")
            if auth_mode == "service_account":
                gmail_account = GmailAccount.objects.filter(
                    is_service_account=True,
                    is_active=True,
                ).first()
            else:
                if request_user:
                    gmail_account = GmailAccount.objects.filter(
                        user=request_user,
                        is_service_account=False,
                        is_active=True,
                    ).first()

        if gmail_account is None:
            return "No Gmail account available for email backfill"

        if gmail_account.is_service_account:
            from integration.tasks import fetch_emails_for_sender_service_account_task

            fetch_emails_for_sender_service_account_task.delay(sender_email)
            return "Initial email backfill queued (service account)"
        else:
            from integration.tasks import fetch_emails_for_sender_task

            fetch_emails_for_sender_task.delay(gmail_account.id, sender_email)
            return "Initial email backfill queued (OAuth)"

    @staticmethod
    def _redirect_to_frontend(
        frontend_url, project_id=None, success=False, message=None, error=None, **kwargs
    ):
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
            "gmail_oauth": "true",
            "success": "true" if success else "false",
        }

        if message:
            params["message"] = message
        if error:
            params["error"] = error

        # Add any additional parameters
        for key, value in kwargs.items():
            if value is not None:
                params[key] = value

        # Build full URL with query string
        redirect_url = f"{base_url}?{urlencode(params)}"
        logger.info(f"Redirecting to frontend: {redirect_url}")

        return redirect(redirect_url)

    @extend_schema(
        request=inline_serializer(
            name="PubSubNotification",
            fields={
                "message": inline_serializer(
                    name="PubSubMessage",
                    fields={
                        "data": serializers.CharField(
                            help_text="Base64-encoded notification data"
                        ),
                        "messageId": serializers.CharField(),
                        "publishTime": serializers.CharField(),
                    },
                ),
                "subscription": serializers.CharField(),
            },
        ),
        responses={
            200: inline_serializer(
                name="PubSubWebhookResponse",
                fields={
                    "status": serializers.CharField(default="success"),
                    "message": serializers.CharField(
                        default="Notification queued for processing"
                    ),
                },
            )
        },
    )
    @action(
        detail=False,
        methods=["post"],
        url_path="pubsub/webhook",
        authentication_classes=[],
        permission_classes=[AllowAny],
    )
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

        try:
            # Extract message from request
            message = request.data.get("message", {})
            encoded_data = message.get("data")

            if not encoded_data:
                logger.warning("Pub/Sub notification missing data field")
                return Response(
                    {"status": "error", "message": "Missing data field"},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            # Decode base64 data
            try:
                decoded_bytes = base64.b64decode(encoded_data)
                decoded_str = decoded_bytes.decode("utf-8")
                notification_data = json.loads(decoded_str)
            except Exception as e:
                logger.error(f"Failed to decode Pub/Sub message data: {e}")
                return Response(
                    {"status": "error", "message": "Invalid message format"},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            # Extract email address and history ID
            email_address = notification_data.get("emailAddress")
            history_id = notification_data.get("historyId")

            if not email_address or not history_id:
                logger.warning(f"Invalid notification data: {notification_data}")
                return Response(
                    {"status": "error", "message": "Missing emailAddress or historyId"},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            auth_mode = getattr(settings, "GMAIL_AUTH_MODE", "service_account")

            if auth_mode == "service_account":
                try:
                    sa_config = ServiceAccountConfig.objects.get(
                        delegated_user_email=email_address,
                        is_active=True,
                        is_watching=True,
                    )
                except ServiceAccountConfig.DoesNotExist:
                    delegated_user = getattr(settings, "GMAIL_DELEGATED_USER", "")
                    sa_file = getattr(settings, "GMAIL_SERVICE_ACCOUNT_FILE", "")

                    if email_address == delegated_user and sa_file:
                        import json as json_lib

                        try:
                            with open(sa_file) as f:
                                creds_data = json_lib.load(f)

                            sa_config = ServiceAccountConfig.objects.create(
                                service_account_email=creds_data.get(
                                    "client_email", ""
                                ),
                                credentials_json=json_lib.dumps(creds_data),
                                delegated_user_email=email_address,
                                is_active=True,
                                is_watching=True,
                                history_id=history_id,
                                scopes=[
                                    "https://www.googleapis.com/auth/gmail.readonly",
                                    "https://www.googleapis.com/auth/gmail.modify",
                                ],
                            )
                            logger.info(
                                f"Auto-created ServiceAccountConfig for {email_address} from env vars"
                            )
                        except Exception as e:
                            logger.error(
                                f"Failed to auto-create ServiceAccountConfig: {e}"
                            )
                            return Response(
                                {
                                    "status": "success",
                                    "message": "Config creation failed",
                                },
                                status=status.HTTP_200_OK,
                            )
                    else:
                        logger.info(
                            f"No active service account config for {email_address}. Ignoring."
                        )
                        return Response(
                            {"status": "success", "message": "Account not monitored"},
                            status=status.HTTP_200_OK,
                        )

                process_service_account_pubsub_task.delay(sa_config.id, history_id)

                logger.info(
                    f"Service account Pub/Sub notification queued: {email_address}, "
                    f"history_id={history_id}"
                )
            else:
                # OAuth mode: look up GmailAccount
                try:
                    gmail_account = GmailAccount.objects.get(
                        email_address=email_address, is_active=True, is_watching=True
                    )
                except GmailAccount.DoesNotExist:
                    logger.info(
                        f"Received notification for non-monitored account: {email_address}. Ignoring."
                    )
                    return Response(
                        {"status": "success", "message": "Account not monitored"},
                        status=status.HTTP_200_OK,
                    )

                process_gmail_pubsub_notification_task.delay(
                    gmail_account.id, history_id
                )

                logger.info(
                    f"Pub/Sub notification received and queued: {email_address}, "
                    f"history_id={history_id}"
                )

            # Return 200 OK immediately (Google requires fast response)
            return Response(
                {"status": "success", "message": "Notification queued for processing"}
            )

        except Exception as e:
            # Log error but still return 200 to avoid Google retries
            logger.error(f"Error processing Pub/Sub webhook: {e}", exc_info=True)

            # Return 200 anyway to prevent Google from retrying
            return Response(
                {
                    "status": "error",
                    "message": "Internal error occurred",
                }
            )

    # =========================================================================
    # Billing Email Endpoints
    # =========================================================================

    @extend_schema(
        responses={
            200: {
                "type": "object",
                "properties": {
                    "success": {"type": "boolean"},
                    "message": {"type": "string"},
                    "task_id": {"type": "string"},
                },
            }
        }
    )
    @action(detail=False, methods=["post"], url_path="process-billing-emails")
    def trigger_billing_processing(self, request):
        """
        Manually trigger billing email processing catch-up.

        Queues all GmailEmails with PDF attachments that have no billing record
        or a pending billing record for processing.

        Example:
            POST /api/v1/integration/gmail/process-billing-emails

        Response:
            {
                "success": true,
                "message": "Billing email processing started",
                "task_id": "abc-123-def"
            }
        """
        from integration.tasks import process_pending_billing_emails_task

        task = process_pending_billing_emails_task.delay()

        logger.info("Triggered billing email processing catch-up")

        return Response(
            {
                "success": True,
                "message": "Billing email processing started",
                "task_id": task.id,
            }
        )

    @extend_schema(
        parameters=[
            OpenApiParameter(
                name="status",
                description="Filter by processing status",
                required=False,
                type=OpenApiTypes.STR,
                location=OpenApiParameter.QUERY,
                enum=["pending", "processing", "completed", "failed", "skipped"],
            ),
            OpenApiParameter(
                name="limit",
                description="Number of records to retrieve",
                required=False,
                type=OpenApiTypes.INT,
                location=OpenApiParameter.QUERY,
                default=50,
            ),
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
                                "sender_email": {"type": "string"},
                                "subject": {"type": "string"},
                                "received_at": {"type": "string"},
                                "processing_status": {"type": "string"},
                                "bills_created": {"type": "array"},
                                "attachments_count": {"type": "integer"},
                            },
                        },
                    },
                },
            }
        },
    )
    @action(detail=False, methods=["get"], url_path="billing-emails")
    def billing_emails(self, request):
        """
        Get billing email processing history.

        Query Parameters:
            status: Filter by processing status (optional)
            limit: Number of records (default: 50)

        Example:
            GET /api/v1/integration/gmail/billing-emails?status=completed&limit=20
        """
        queryset = (
            BillingEmail.objects.filter(is_active=True)
            .select_related("gmail_email")
            .order_by("-created_at")
        )

        processing_status = request.query_params.get("status")
        if processing_status:
            queryset = queryset.filter(processing_status=processing_status)

        limit = int(request.query_params.get("limit", 50))
        billing_emails = queryset[:limit]

        billing_emails_data = []
        for record in billing_emails:
            bills_created = []
            result = record.processing_result or {}
            if result.get("bills_created") and result.get("bill_codes"):
                for bill_id, bill_code in zip(
                    result["bills_created"], result.get("bill_codes", [])
                ):
                    bills_created.append({"id": bill_id, "code": bill_code})

            gmail_email = record.gmail_email
            billing_emails_data.append(
                {
                    "id": record.id,
                    "gmail_email_id": gmail_email.id if gmail_email else None,
                    "sender_email": gmail_email.sender_email if gmail_email else None,
                    "sender_name": gmail_email.sender_name if gmail_email else None,
                    "subject": gmail_email.subject if gmail_email else None,
                    "received_at": gmail_email.received_at.isoformat()
                    if gmail_email and gmail_email.received_at
                    else None,
                    "processing_status": record.processing_status,
                    "processed_at": record.processed_at.isoformat()
                    if record.processed_at
                    else None,
                    "bills_created": bills_created,
                    "attachments_count": gmail_email.attachments_count
                    if gmail_email
                    else 0,
                    "processing_result": record.processing_result,
                }
            )

        return Response(
            {"count": len(billing_emails_data), "billing_emails": billing_emails_data}
        )

    @extend_schema(
        parameters=[
            OpenApiParameter(
                name="billing_email_id",
                description="Billing Email ID",
                required=True,
                type=OpenApiTypes.INT,
                location=OpenApiParameter.PATH,
            )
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
    @action(
        detail=False,
        methods=["post"],
        url_path="reprocess-billing-email/(?P<billing_email_id>[^/.]+)",
    )
    def reprocess_billing_email(self, request, billing_email_id=None):
        """
        Reprocess a billing email (retry failed processing).

        Resets the processing status and queues for immediate reprocessing.

        Example:
            POST /api/v1/integration/gmail/reprocess-billing-email/1

        Response:
            {
                "success": true,
                "message": "Billing email queued for reprocessing"
            }
        """
        try:
            billing_email = BillingEmail.objects.get(
                id=billing_email_id, is_active=True
            )
        except BillingEmail.DoesNotExist:
            return Response(
                {"error": "Billing email not found"}, status=status.HTTP_404_NOT_FOUND
            )

        # Reset status to pending
        billing_email.processing_status = ProcessingStatus.PENDING
        billing_email.processing_result = {}
        billing_email.processed_at = None
        billing_email.save(
            update_fields=["processing_status", "processing_result", "processed_at"]
        )

        # Queue for immediate reprocessing
        if billing_email.gmail_email_id:
            from integration.tasks import process_billing_for_email_task

            process_billing_for_email_task.delay(billing_email.gmail_email_id)

        logger.info(
            f"Reset and queued billing email {billing_email_id} for reprocessing"
        )

        return Response(
            {"success": True, "message": "Billing email queued for reprocessing"}
        )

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
    @action(detail=False, methods=["get"], url_path="threads")
    def threads(self, request):
        """
        List email threads with optional filters.

        GET /api/v1/integration/gmail/threads?client_id=1&limit=20
        """
        queryset = (
            EmailThread.objects.filter(
                is_active=True,
            )
            .select_related("client", "project")
            .order_by("-last_message_at")
        )

        client_id = request.query_params.get("client_id")
        if client_id:
            queryset = queryset.filter(client_id=client_id)

        project_id = request.query_params.get("project_id")
        if project_id:
            queryset = queryset.filter(project_id=project_id)

        limit = int(request.query_params.get("limit", 50))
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
    @action(detail=False, methods=["get"], url_path="threads/(?P<thread_id>[^/.]+)")
    def thread_detail(self, request, thread_id=None):
        """
        Get email thread with all emails.

        GET /api/v1/integration/gmail/threads/1
        """
        try:
            thread = EmailThread.objects.select_related(
                "client",
                "project",
                "linked_by",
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
    @action(
        detail=False, methods=["post"], url_path="threads/(?P<thread_id>[^/.]+)/link"
    )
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

        client_id = serializer.validated_data.get("client_id")
        project_id = serializer.validated_data.get("project_id")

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
        thread.save(update_fields=["client", "project", "auto_linked", "linked_by"])

        logger.info(
            f"Thread {thread_id} linked: client={thread.client_id}, project={thread.project_id} "
            f"by {request.user.email}"
        )

        return Response(
            {
                "success": True,
                "message": "Thread linked successfully",
            }
        )

    # =========================================================================
    # Sender Mapping Endpoints
    # =========================================================================

    @extend_schema(
        parameters=[
            OpenApiParameter(
                name="project_id",
                description="Filter by project ID",
                required=False,
                type=OpenApiTypes.INT,
                location=OpenApiParameter.QUERY,
            ),
            OpenApiParameter(
                name="client_id",
                description="Filter by client ID",
                required=False,
                type=OpenApiTypes.INT,
                location=OpenApiParameter.QUERY,
            ),
        ],
        responses={
            200: inline_serializer(
                name="SenderMappingsResponse",
                fields={
                    "client_mappings": SenderClientMappingSerializer(many=True),
                    "project_mappings": SenderProjectMappingSerializer(many=True),
                },
            )
        },
    )
    @action(detail=False, methods=["get"], url_path="sender-mappings")
    def sender_mappings(self, request):
        """
        List sender-client and sender-project mappings.

        Supports optional filtering by project_id or client_id query params.

        GET /api/v1/integration/gmail/sender-mappings
        GET /api/v1/integration/gmail/sender-mappings?project_id=5
        GET /api/v1/integration/gmail/sender-mappings?client_id=3
        """
        project_id = request.query_params.get("project_id")
        client_id = request.query_params.get("client_id")

        client_qs = SenderClientMapping.objects.filter(is_active=True).select_related(
            "client", "mapped_by"
        )
        project_qs = SenderProjectMapping.objects.filter(is_active=True).select_related(
            "project", "mapped_by"
        )

        if project_id:
            project_qs = project_qs.filter(project_id=project_id)
            sender_emails = project_qs.values_list("sender_email", flat=True)
            client_qs = client_qs.filter(sender_email__in=sender_emails)

        if client_id:
            client_qs = client_qs.filter(client_id=client_id)
            sender_emails = client_qs.values_list("sender_email", flat=True)
            project_qs = project_qs.filter(sender_email__in=sender_emails)

        return Response(
            {
                "client_mappings": SenderClientMappingSerializer(
                    client_qs.order_by("sender_email"), many=True
                ).data,
                "project_mappings": SenderProjectMappingSerializer(
                    project_qs.order_by("sender_email"), many=True
                ).data,
            }
        )

    @extend_schema(
        request=CreateSenderMappingSerializer,
        responses={
            201: inline_serializer(
                name="CreateSenderMappingResponse",
                fields={
                    "success": serializers.BooleanField(),
                    "message": serializers.CharField(),
                    "client_mapping": SenderClientMappingSerializer(required=False),
                    "project_mapping": SenderProjectMappingSerializer(required=False),
                },
            )
        },
    )
    @action(detail=False, methods=["post"], url_path="sender-mappings/create")
    def create_sender_mapping(self, request):
        """
        Create a sender-client and/or sender-project mapping.
        When project_id is provided, triggers a historical email backfill for the sender
        using the specified Gmail account (service or OAuth). If gmail_account_id is omitted,
        the account is auto-detected from GMAIL_AUTH_MODE or the requesting user's OAuth accounts.

        POST /api/v1/integration/gmail/sender-mappings/create
        Body: {"sender_email": "john@acme.com", "client_id": 1, "project_id": 2, "gmail_account_id": 3}
        """
        serializer = CreateSenderMappingSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        sender_email = serializer.validated_data["sender_email"].lower()
        client_id = serializer.validated_data.get("client_id")
        project_id = serializer.validated_data.get("project_id")
        gmail_account_id = serializer.validated_data.get("gmail_account_id")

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
                    "client": client,
                    "mapped_by": request.user,
                    "is_auto_mapped": False,
                    "is_active": True,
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
                    "mapped_by": request.user,
                    "is_active": True,
                },
            )
            result["project_mapping"] = SenderProjectMappingSerializer(mapping).data
            messages.append(f"{'Created' if created else 'Updated'} project mapping")

            # Trigger historical email backfill for the selected account
            fetch_status = self._trigger_sender_backfill(
                sender_email=sender_email,
                gmail_account_id=gmail_account_id,
                request_user=request.user,
            )
            result["fetch_status"] = fetch_status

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
    @action(
        detail=False,
        methods=["delete"],
        url_path="sender-mappings/(?P<mapping_id>[^/.]+)",
    )
    def delete_sender_mapping(self, request, mapping_id=None):
        """
        Delete a sender mapping (soft delete).

        DELETE /api/v1/integration/gmail/sender-mappings/1?type=client
        """
        mapping_type = request.query_params.get("type")
        if mapping_type not in ("client", "project"):
            return Response(
                {"error": "Query param 'type' must be 'client' or 'project'"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if mapping_type == "client":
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
        mapping.save(update_fields=["is_active"])

        logger.info(
            f"Deleted {mapping_type} sender mapping {mapping_id} "
            f"by {request.user.email}"
        )

        return Response(
            {
                "success": True,
                "message": f"Sender {mapping_type} mapping removed",
            }
        )

    @extend_schema(
        responses={200: ServiceAccountStatusSerializer},
    )
    @action(detail=False, methods=["get"], url_path="service-account/status")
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
    @action(detail=False, methods=["post"], url_path="service-account/setup-watch")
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

        try:
            result = async_to_sync(GmailWatchService.setup_watch_service_account)(
                config
            )
            logger.info(f"Service account watch set up: {result}")

            return Response(
                {
                    "success": True,
                    "message": "Watch set up successfully",
                    "watch_expiration": config.watch_expiration.isoformat()
                    if config.watch_expiration
                    else None,
                }
            )
        except Exception as e:
            logger.error(f"Failed to set up service account watch: {e}", exc_info=True)
            return Response(
                {"error": f"Failed to set up watch: {str(e)}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )
