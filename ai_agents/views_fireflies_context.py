"""
Fireflies context injection API views (Phase 1).
"""

from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import response, status
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.views import APIView

from ai_agents.serializers_fireflies_context import (
    FirefliesContextAttachLinkSerializer,
    FirefliesContextDismissSerializer,
    FirefliesContextUploadMarkdownSerializer,
)
from ai_agents.services.fireflies_context_attach import (
    FirefliesContextAttachService,
    MeetingIdentifierError,
    MeetingNotFoundError,
    MeetingUrlNotSupportedError,
)
from ai_agents.services.fireflies_context_entities import (
    TargetObjectNotFoundError,
    UnsupportedTargetError,
    resolve_target_object,
)
from ai_agents.services.fireflies_context_markdown import (
    FirefliesContextMarkdownUploadService,
    MarkdownIngestError,
)
from ai_agents.services.fireflies_context_suggestions import (
    FirefliesContextSuggestionService,
)
from user.constants import UserRoleChoices


def _staff_only_response(user):
    if getattr(user, "role", None) == UserRoleChoices.CLIENT:
        return response.Response(
            {"detail": "Fireflies context APIs are staff-only."},
            status=status.HTTP_403_FORBIDDEN,
        )
    return None


class FirefliesContextSuggestionsView(APIView):
    """
    GET proactive Fireflies meeting suggestion for a Scout object.

    Staff-only. Returns at most one unprocessed meeting from the last 48 hours
    with participant index overlap.
    """

    permission_classes = [IsAuthenticated]

    @extend_schema(
        parameters=[
            OpenApiParameter("app_label", str, required=True),
            OpenApiParameter("content_type", str, required=True),
            OpenApiParameter("object_id", int, required=True),
        ],
        responses={200: dict},
    )
    def get(self, request):
        user = request.user
        denied = _staff_only_response(user)
        if denied:
            return denied

        app_label = (request.query_params.get("app_label") or "").strip()
        content_type = (request.query_params.get("content_type") or "").strip()
        object_id_raw = request.query_params.get("object_id")

        if not app_label or not content_type or object_id_raw in (None, ""):
            return response.Response(
                {
                    "detail": "app_label, content_type, and object_id are required.",
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            object_id = int(object_id_raw)
        except (TypeError, ValueError):
            return response.Response(
                {"detail": "object_id must be an integer."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            resolve_target_object(app_label, content_type, object_id)
        except UnsupportedTargetError as exc:
            return response.Response(
                {"detail": str(exc)},
                status=status.HTTP_400_BAD_REQUEST,
            )
        except TargetObjectNotFoundError:
            return response.Response(
                {"detail": "Target object not found."},
                status=status.HTTP_404_NOT_FOUND,
            )

        suggestion = FirefliesContextSuggestionService.get_suggestion(
            user=user,
            app_label=app_label,
            content_type=content_type,
            object_id=object_id,
        )
        return response.Response(suggestion.to_dict())


class FirefliesContextAttachLinkView(APIView):
    """POST attach a Fireflies meeting to a Scout object."""

    permission_classes = [IsAuthenticated]

    @extend_schema(request=FirefliesContextAttachLinkSerializer, responses={200: dict})
    def post(self, request):
        denied = _staff_only_response(request.user)
        if denied:
            return denied

        serializer = FirefliesContextAttachLinkSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        try:
            resolve_target_object(
                data["app_label"],
                data["content_type"],
                data["object_id"],
            )
        except UnsupportedTargetError as exc:
            return response.Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        except TargetObjectNotFoundError:
            return response.Response(
                {"detail": "Target object not found."},
                status=status.HTTP_404_NOT_FOUND,
            )

        try:
            result = FirefliesContextAttachService.attach_link(
                user=request.user,
                app_label=data["app_label"],
                content_type=data["content_type"],
                object_id=data["object_id"],
                meeting_db_id=data.get("meeting_db_id"),
                fireflies_id=data.get("fireflies_id"),
                meeting_url=data.get("meeting_url"),
            )
        except MeetingUrlNotSupportedError as exc:
            return response.Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        except MeetingIdentifierError as exc:
            return response.Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        except MeetingNotFoundError as exc:
            return response.Response({"detail": str(exc)}, status=status.HTTP_404_NOT_FOUND)

        return response.Response(result.to_dict())


class FirefliesContextDismissView(APIView):
    """POST dismiss a proactive Fireflies suggestion for a Scout object."""

    permission_classes = [IsAuthenticated]

    @extend_schema(request=FirefliesContextDismissSerializer, responses={200: dict})
    def post(self, request):
        denied = _staff_only_response(request.user)
        if denied:
            return denied

        serializer = FirefliesContextDismissSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        try:
            resolve_target_object(
                data["app_label"],
                data["content_type"],
                data["object_id"],
            )
        except UnsupportedTargetError as exc:
            return response.Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        except TargetObjectNotFoundError:
            return response.Response(
                {"detail": "Target object not found."},
                status=status.HTTP_404_NOT_FOUND,
            )

        try:
            result = FirefliesContextAttachService.dismiss_suggestion(
                user=request.user,
                app_label=data["app_label"],
                content_type=data["content_type"],
                object_id=data["object_id"],
                meeting_db_id=data["meeting_db_id"],
            )
        except MeetingNotFoundError as exc:
            return response.Response({"detail": str(exc)}, status=status.HTTP_404_NOT_FOUND)

        return response.Response(result.to_dict())


class FirefliesContextUploadMarkdownView(APIView):
    """POST upload a Markdown transcript and attach it to a Scout object."""

    permission_classes = [IsAuthenticated]
    parser_classes = [MultiPartParser, FormParser]

    @extend_schema(
        request=FirefliesContextUploadMarkdownSerializer,
        responses={200: dict},
    )
    def post(self, request):
        denied = _staff_only_response(request.user)
        if denied:
            return denied

        serializer = FirefliesContextUploadMarkdownSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        try:
            resolve_target_object(
                data["app_label"],
                data["content_type"],
                data["object_id"],
            )
        except UnsupportedTargetError as exc:
            return response.Response(
                {"detail": str(exc)},
                status=status.HTTP_400_BAD_REQUEST,
            )
        except TargetObjectNotFoundError:
            return response.Response(
                {"detail": "Target object not found."},
                status=status.HTTP_404_NOT_FOUND,
            )

        uploaded = data["file"]
        try:
            raw = uploaded.read()
            if not isinstance(raw, bytes):
                raw = str(raw).encode("utf-8")
            result = FirefliesContextMarkdownUploadService.upload_markdown(
                user=request.user,
                app_label=data["app_label"],
                content_type=data["content_type"],
                object_id=data["object_id"],
                file_bytes=raw,
                title=(data.get("title") or "").strip() or None,
                meeting_date=data.get("meeting_date"),
            )
        except MarkdownIngestError as exc:
            return response.Response(
                {"detail": str(exc)},
                status=status.HTTP_400_BAD_REQUEST,
            )

        return response.Response(
            {
                "meeting_db_id": result.meeting_db_id,
                "fireflies_id": result.fireflies_id,
                "injection_id": result.injection_id,
            }
        )
