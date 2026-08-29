"""
Fireflies context injection API views.
"""

from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import response, status
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.views import APIView

from ai_agents.serializers_fireflies_context import (
    FirefliesContextApplySerializer,
    FirefliesContextAttachLinkSerializer,
    FirefliesContextDismissSerializer,
    FirefliesContextRetainSerializer,
    FirefliesContextScopeSerializer,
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
from ai_agents.services.fireflies_context_execution import (
    FirefliesContextExecutionService,
)
from ai_agents.services.fireflies_context_injection_service import (
    FirefliesContextInjectionService,
)
from ai_agents.services.fireflies_context_library import FirefliesContextLibraryService
from ai_agents.services.fireflies_context_markdown import (
    FirefliesContextMarkdownUploadService,
    MarkdownIngestError,
)
from ai_agents.services.fireflies_context_matching import FirefliesContextMatchingService
from ai_agents.services.fireflies_context_actions import FirefliesContextActionProposalService
from ai_agents.services.fireflies_context_suggestions import (
    FirefliesContextSuggestionService,
)
from integration.models import FirefliesContextInjection
from user.constants import UserRoleChoices


def _staff_only_response(user):
    if getattr(user, "role", None) == UserRoleChoices.CLIENT:
        return response.Response(
            {"detail": "Fireflies context APIs are staff-only."},
            status=status.HTTP_403_FORBIDDEN,
        )
    return None


class FirefliesContextSuggestionsView(APIView):
    """GET proactive Fireflies meeting suggestion for a Scout object."""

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
                {"detail": "app_label, content_type, and object_id are required."},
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
            return response.Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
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
                from_proactive=data.get("from_proactive", False),
                auto_extract=data.get("auto_extract", True),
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
            return response.Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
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
                auto_extract=data.get("auto_extract", True),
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


class FirefliesContextInjectionListView(APIView):
    """GET list of context injections for the Context hub."""

    permission_classes = [IsAuthenticated]

    @extend_schema(
        parameters=[
            OpenApiParameter("status", str, required=False),
            OpenApiParameter("limit", int, required=False),
            OpenApiParameter("offset", int, required=False),
        ],
        responses={200: dict},
    )
    def get(self, request):
        denied = _staff_only_response(request.user)
        if denied:
            return denied

        status_filter = (request.query_params.get("status") or "").strip() or None
        try:
            limit = int(request.query_params.get("limit") or 50)
            offset = int(request.query_params.get("offset") or 0)
        except ValueError:
            return response.Response(
                {"detail": "limit and offset must be integers."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        payload = FirefliesContextInjectionService.list_injections(
            status=status_filter,
            limit=min(limit, 100),
            offset=max(offset, 0),
        )
        return response.Response(payload)


class FirefliesContextInjectionDetailView(APIView):
    """GET detail for a single context injection."""

    permission_classes = [IsAuthenticated]

    def get(self, request, injection_id: int):
        denied = _staff_only_response(request.user)
        if denied:
            return denied

        detail = FirefliesContextInjectionService.get_detail(injection_id)
        if not detail:
            return response.Response(
                {"detail": "Injection not found."},
                status=status.HTTP_404_NOT_FOUND,
            )
        return response.Response(detail)


class FirefliesContextInjectionExtractView(APIView):
    """POST trigger or retry extraction pipeline."""

    permission_classes = [IsAuthenticated]

    def post(self, request, injection_id: int):
        denied = _staff_only_response(request.user)
        if denied:
            return denied

        if not FirefliesContextInjection.objects.filter(pk=injection_id).exists():
            return response.Response(
                {"detail": "Injection not found."},
                status=status.HTTP_404_NOT_FOUND,
            )

        from integration.tasks import extract_fireflies_context_injection_task

        extract_fireflies_context_injection_task.delay(injection_id)
        return response.Response(
            {"status": "processing", "injection_id": injection_id},
            status=status.HTTP_202_ACCEPTED,
        )


class FirefliesContextInjectionScopeView(APIView):
    """PATCH scope metadata (client, project, attendees) for markdown meetings."""

    permission_classes = [IsAuthenticated]

    @extend_schema(request=FirefliesContextScopeSerializer, responses={200: dict})
    def patch(self, request, injection_id: int):
        denied = _staff_only_response(request.user)
        if denied:
            return denied

        serializer = FirefliesContextScopeSerializer(data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)

        try:
            injection = FirefliesContextInjection.objects.get(pk=injection_id)
        except FirefliesContextInjection.DoesNotExist:
            return response.Response(
                {"detail": "Injection not found."},
                status=status.HTTP_404_NOT_FOUND,
            )

        detail = FirefliesContextInjectionService.update_scope(
            injection_id,
            serializer.validated_data,
        )
        return response.Response(detail)


class FirefliesContextInjectionRematchView(APIView):
    """POST re-run matching and action proposals after scope change."""

    permission_classes = [IsAuthenticated]

    def post(self, request, injection_id: int):
        denied = _staff_only_response(request.user)
        if denied:
            return denied

        try:
            injection = FirefliesContextInjection.objects.select_related(
                "meeting",
                "content_type",
            ).get(pk=injection_id)
        except FirefliesContextInjection.DoesNotExist:
            return response.Response(
                {"detail": "Injection not found."},
                status=status.HTTP_404_NOT_FOUND,
            )

        FirefliesContextMatchingService.enrich_injection_items(injection)
        injection.refresh_from_db()
        FirefliesContextActionProposalService.enrich_proposed_actions(injection)
        detail = FirefliesContextInjectionService.get_detail(injection_id)
        return response.Response(detail)


class FirefliesContextInjectionApplyView(APIView):
    """POST apply user-confirmed item selections."""

    permission_classes = [IsAuthenticated]

    @extend_schema(request=FirefliesContextApplySerializer, responses={200: dict})
    def post(self, request, injection_id: int):
        denied = _staff_only_response(request.user)
        if denied:
            return denied

        serializer = FirefliesContextApplySerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        try:
            injection = FirefliesContextInjection.objects.select_related(
                "meeting",
                "content_type",
            ).get(pk=injection_id)
        except FirefliesContextInjection.DoesNotExist:
            return response.Response(
                {"detail": "Injection not found."},
                status=status.HTTP_404_NOT_FOUND,
            )

        result = FirefliesContextExecutionService.apply_injection(
            injection,
            user=request.user,
            selections=data["items"],
            retain_for_context=data.get("retain_for_context", False),
        )
        detail = FirefliesContextInjectionService.get_detail(injection_id)
        return response.Response({"apply_result": result, "injection": detail})


class FirefliesContextLibraryListView(APIView):
    """GET retained context library entries."""

    permission_classes = [IsAuthenticated]

    @extend_schema(
        parameters=[
            OpenApiParameter("limit", int, required=False),
            OpenApiParameter("offset", int, required=False),
            OpenApiParameter("client_profile_id", int, required=False),
        ],
        responses={200: dict},
    )
    def get(self, request):
        denied = _staff_only_response(request.user)
        if denied:
            return denied

        try:
            limit = int(request.query_params.get("limit") or 50)
            offset = int(request.query_params.get("offset") or 0)
            client_profile_id = request.query_params.get("client_profile_id")
            client_profile_id = int(client_profile_id) if client_profile_id else None
        except ValueError:
            return response.Response(
                {"detail": "limit, offset, and client_profile_id must be integers."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        payload = FirefliesContextLibraryService.list_retained(
            limit=min(limit, 100),
            offset=max(offset, 0),
            client_profile_id=client_profile_id,
        )
        return response.Response(payload)


class FirefliesContextLibrarySearchView(APIView):
    """GET search retained context library entries."""

    permission_classes = [IsAuthenticated]

    @extend_schema(
        parameters=[
            OpenApiParameter("q", str, required=True),
            OpenApiParameter("limit", int, required=False),
            OpenApiParameter("offset", int, required=False),
            OpenApiParameter("client_profile_id", int, required=False),
        ],
        responses={200: dict},
    )
    def get(self, request):
        denied = _staff_only_response(request.user)
        if denied:
            return denied

        query = (request.query_params.get("q") or "").strip()
        if not query:
            return response.Response(
                {"detail": "Query parameter q is required."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            limit = int(request.query_params.get("limit") or 20)
            offset = int(request.query_params.get("offset") or 0)
            client_profile_id = request.query_params.get("client_profile_id")
            client_profile_id = int(client_profile_id) if client_profile_id else None
        except ValueError:
            return response.Response(
                {"detail": "limit, offset, and client_profile_id must be integers."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        payload = FirefliesContextLibraryService.search(
            query=query,
            limit=min(limit, 100),
            offset=max(offset, 0),
            client_profile_id=client_profile_id,
        )
        return response.Response(payload)


class FirefliesContextInjectionRetainView(APIView):
    """PATCH set or clear retain_for_context on an injection."""

    permission_classes = [IsAuthenticated]

    @extend_schema(request=FirefliesContextRetainSerializer, responses={200: dict})
    def patch(self, request, injection_id: int):
        denied = _staff_only_response(request.user)
        if denied:
            return denied

        serializer = FirefliesContextRetainSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        retained = serializer.validated_data["retain_for_context"]

        entry = FirefliesContextLibraryService.set_retained(injection_id, retained)
        if not entry:
            return response.Response(
                {"detail": "Injection not found."},
                status=status.HTTP_404_NOT_FOUND,
            )
        return response.Response(entry)
