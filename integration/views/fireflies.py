"""
API views for Fireflies.ai integration.
Provides webhook endpoint for receiving meeting transcripts.
"""

import logging

from django.shortcuts import get_object_or_404
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import csrf_exempt
from drf_spectacular.utils import extend_schema, extend_schema_view
from rest_framework import mixins, status, viewsets
from rest_framework.decorators import action
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response

from integration.models import FirefliesMeeting, MeetingAttachment
from integration.serializers.fireflies import MeetingAttachmentSerializer
from integration.services import FirefliesService
from integration.tasks import (
    process_fireflies_webhook_task,
)

logger = logging.getLogger(__name__)


def resolve_fireflies_meeting(meeting_id: str) -> FirefliesMeeting:
    """Lookup by DB id first, then by fireflies_id."""
    try:
        return FirefliesMeeting.objects.get(id=int(meeting_id))
    except (FirefliesMeeting.DoesNotExist, ValueError, TypeError):
        return get_object_or_404(FirefliesMeeting, fireflies_id=meeting_id)


@method_decorator(csrf_exempt, name="dispatch")
@extend_schema_view()
class FirefliesViewSet(viewsets.GenericViewSet):
    """
    ViewSet for Fireflies.ai integration endpoints.
    Handles webhook notifications and meeting transcript management.
    """

    permission_classes = [AllowAny]
    serializer_class = None

    @extend_schema(
        methods=["post"],
        summary="Fireflies Webhook",
        description="Receives webhook notifications from Fireflies.ai when transcription completes",
        request={
            "type": "object",
            "properties": {
                "meetingId": {"type": "string", "description": "Fireflies meeting ID"},
                "eventType": {"type": "string", "description": "Type of event"},
                "clientReferenceId": {
                    "type": "string",
                    "description": "Custom reference ID",
                },
            },
            "required": ["meetingId"],
        },
        responses={
            200: {
                "type": "object",
                "properties": {
                    "status": {"type": "string", "example": "success"},
                    "message": {"type": "string", "example": "Webhook received"},
                },
            },
            400: {
                "type": "object",
                "properties": {
                    "status": {"type": "string", "example": "error"},
                    "message": {"type": "string"},
                },
            },
        },
    )
    @action(
        detail=False,
        methods=["get", "post"],
        url_path="webhook",
        permission_classes=[AllowAny],
    )
    def webhook(self, request):
        """
        Handle Fireflies webhook notifications.

        This endpoint receives real-time notifications from Fireflies.ai
        when a meeting transcription is complete. The webhook contains
        basic meeting info (meetingId, eventType, clientReferenceId).

        Also handles GET requests for webhook testing from Fireflies dashboard.
        """
        logger.info(
            f"Fireflies webhook received: method={request.method}, data={request.data}"
        )

        try:
            meeting_id = (
                request.data.get("meetingId")
                or request.data.get("meeting_id")
                or request.query_params.get("meetingId")
                or request.query_params.get("meeting_id")
            )
            event_type = (
                request.data.get("event")
                or request.data.get("eventType")
                or request.data.get("event_type")
                or "transcription_completed"
            )
            client_reference_id = request.data.get(
                "clientReferenceId"
            ) or request.data.get("client_reference_id")

            if not meeting_id:
                logger.warning(
                    f"Fireflies webhook missing meetingId. Received data: {request.data}"
                )
                return Response(
                    {"status": "error", "message": "Missing meetingId field"},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            logger.info(
                f"Fireflies webhook received: meeting_id={meeting_id}, "
                f"event_type={event_type}, client_reference_id={client_reference_id}"
            )

            event_type_mapping = {
                "meeting.transcribed": "transcription_completed",
                "meeting.summarized": "summary_completed",
            }
            mapped_event_type = event_type_mapping.get(event_type, event_type)

            process_fireflies_webhook_task.delay(
                meeting_id=meeting_id,
                client_reference_id=client_reference_id,
            )

            return Response(
                {"status": "success", "message": "Webhook received, processing queued"},
                status=status.HTTP_200_OK,
            )

        except Exception as e:
            logger.error(f"Error processing Fireflies webhook: {e}", exc_info=True)
            return Response(
                {"status": "error", "message": str(e)},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

    @extend_schema(
        methods=["get"],
        summary="List Fireflies Meetings",
        description="Get all meeting transcripts stored from Fireflies",
        responses={
            200: {
                "type": "object",
                "properties": {
                    "results": {"type": "array", "items": {"type": "object"}},
                },
            },
        },
    )
    @action(detail=False, methods=["get"], url_path="meetings")
    def list_meetings(self, request):
        """
        List all Fireflies meetings stored in the system.
        """
        from integration.serializers import FirefliesMeetingSerializer

        meetings = FirefliesMeeting.objects.all()[:50]
        serializer = FirefliesMeetingSerializer(meetings, many=True)
        return Response({"results": serializer.data})

    @extend_schema(
        methods=["get"],
        summary="Get Meeting Details",
        description="Get details of a specific Fireflies meeting by fireflies_id or database id",
        responses={
            200: {
                "type": "object",
                "properties": {
                    "id": {"type": "integer"},
                    "fireflies_id": {"type": "string"},
                    "title": {"type": "string"},
                    "transcript_text": {"type": "string"},
                    "summary": {"type": "string"},
                    "is_processed": {"type": "boolean"},
                },
            },
        },
    )
    @action(detail=False, methods=["get"], url_path="meetings/(?P<meeting_id>[^/.]+)")
    def meeting_detail(self, request, meeting_id=None):
        """
        Get details of a specific Fireflies meeting.
        Can lookup by fireflies_id (string) or database id (integer).
        """
        from integration.serializers import FirefliesMeetingSerializer

        try:
            meeting = FirefliesMeeting.objects.get(fireflies_id=meeting_id)
            serializer = FirefliesMeetingSerializer(meeting)
            return Response(serializer.data)
        except FirefliesMeeting.DoesNotExist:
            try:
                meeting = FirefliesMeeting.objects.get(id=int(meeting_id))
                serializer = FirefliesMeetingSerializer(meeting)
                return Response(serializer.data)
            except (FirefliesMeeting.DoesNotExist, ValueError):
                return Response(
                    {"status": "error", "message": "Meeting not found"},
                    status=status.HTTP_404_NOT_FOUND,
                )

    @extend_schema(
        methods=["post"],
        summary="Resolve Intake Badge",
        description="Resolve a meeting intake badge: select client, pass to others, or disregard.",
        request={
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["select_client", "pass", "disregard"]},
                "project_id": {"type": "integer", "description": "Required for select_client"},
                "user_ids": {
                    "type": "array",
                    "items": {"type": "integer"},
                    "description": "User IDs for pass action",
                },
            },
            "required": ["action"],
        },
        responses={200: {"type": "object"}},
    )
    @action(detail=False, methods=["post"], url_path="meetings/(?P<meeting_id>[^/.]+)/resolve-intake")
    def resolve_intake(self, request, meeting_id=None):
        """
        Resolve meeting intake: select client, pass, or disregard.
        """
        from integration.services.intake_service import IntakeService

        try:
            meeting = FirefliesMeeting.objects.get(id=int(meeting_id))
        except (FirefliesMeeting.DoesNotExist, ValueError):
            try:
                meeting = FirefliesMeeting.objects.get(fireflies_id=meeting_id)
            except FirefliesMeeting.DoesNotExist:
                return Response(
                    {"status": "error", "message": "Meeting not found"},
                    status=status.HTTP_404_NOT_FOUND,
                )

        action = request.data.get("action")
        if action not in ("select_client", "pass", "disregard"):
            return Response(
                {"status": "error", "message": "Invalid action. Use: select_client, pass, disregard"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if action == "select_client":
            project_id = request.data.get("project_id")
            if not project_id:
                return Response(
                    {"status": "error", "message": "project_id is required for select_client"},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            result = IntakeService.select_client(meeting.id, project_id)
        elif action == "pass":
            user_ids = request.data.get("user_ids", [])
            result = IntakeService.pass_intake(meeting.id, user_ids)
        else:
            result = IntakeService.disregard(meeting.id)

        return Response(result)

    @extend_schema(
        methods=["post"],
        summary="Accept prospect opportunity offer",
        description="Create an Opportunity from a new-prospect Fireflies meeting (A9).",
        request={
            "type": "object",
            "properties": {
                "client_id": {"type": "integer"},
                "title": {"type": "string"},
                "scope_summary": {"type": "string"},
                "intake_answers": {"type": "object"},
            },
            "required": ["client_id"],
        },
        responses={200: {"type": "object"}},
    )
    @action(
        detail=False,
        methods=["post"],
        url_path="meetings/(?P<meeting_id>[^/.]+)/prospect-opportunity",
    )
    def prospect_opportunity(self, request, meeting_id=None):
        """Accept structured new-prospect opportunity offer."""
        if not request.user or not request.user.is_authenticated:
            return Response(
                {"success": False, "error": "Authentication required"},
                status=status.HTTP_401_UNAUTHORIZED,
            )
        from integration.services.fireflies_opportunity_intake import (
            accept_prospect_opportunity_offer,
        )

        meeting = resolve_fireflies_meeting(meeting_id)
        client_id = request.data.get("client_id")
        if not client_id:
            return Response(
                {"success": False, "error": "client_id is required"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        result = accept_prospect_opportunity_offer(
            meeting,
            client_id=int(client_id),
            title=request.data.get("title"),
            scope_summary=request.data.get("scope_summary"),
            intake_answers=request.data.get("intake_answers"),
        )
        http_status = (
            status.HTTP_200_OK if result.get("success") else status.HTTP_400_BAD_REQUEST
        )
        return Response(result, status=http_status)

    @extend_schema(
        methods=["post"],
        summary="Reprocess Meeting",
        description="Re-trigger the intake and extraction pipeline for a meeting. Reversible at any time.",
        responses={200: {"type": "object"}},
    )
    @action(detail=False, methods=["post"], url_path="meetings/(?P<meeting_id>[^/.]+)/reprocess")
    def reprocess_meeting(self, request, meeting_id=None):
        """
        Reprocess a meeting: reset status and re-run the intake pipeline.
        """
        from ai_agents.models import ActionItemBadge

        try:
            meeting = FirefliesMeeting.objects.get(id=int(meeting_id))
        except (FirefliesMeeting.DoesNotExist, ValueError):
            return Response(
                {"status": "error", "message": "Meeting not found"},
                status=status.HTTP_404_NOT_FOUND,
            )

        ActionItemBadge.objects.filter(
            source_meeting=meeting,
            resolved_at__isnull=True,
        ).delete()

        meeting.status = "intake_pending"
        meeting.is_processed = False
        meeting.processing_status = "pending"
        meeting.processing_result = {}
        meeting.save(update_fields=["status", "is_processed", "processing_status", "processing_result"])

        process_fireflies_webhook_task.delay(meeting_id=meeting.fireflies_id)

        return Response({
            "status": "success",
            "message": f"Meeting {meeting_id} queued for reprocessing",
            "meeting_id": meeting.id,
        })


class MeetingAttachmentViewSet(
    mixins.ListModelMixin,
    mixins.CreateModelMixin,
    mixins.DestroyModelMixin,
    viewsets.GenericViewSet,
):
    """
    Nested attachments for a Fireflies meeting.

    GET/POST  .../fireflies/meetings/{meeting_id}/attachments/
    DELETE    .../fireflies/meetings/{meeting_id}/attachments/{id}/
    """

    serializer_class = MeetingAttachmentSerializer
    parser_classes = [MultiPartParser, FormParser]
    permission_classes = [IsAuthenticated]

    def get_meeting(self) -> FirefliesMeeting:
        return resolve_fireflies_meeting(self.kwargs["meeting_id"])

    def get_queryset(self):
        meeting = self.get_meeting()
        return MeetingAttachment.objects.filter(meeting_id=meeting.id).select_related(
            "uploaded_by", "meeting"
        )

    def perform_create(self, serializer):
        meeting = self.get_meeting()
        serializer.save(meeting=meeting, uploaded_by=self.request.user)
