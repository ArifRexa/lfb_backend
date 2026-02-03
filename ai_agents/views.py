"""
AI Agents Views

Views for chat session management - only accessible to management roles.
"""
from django.db.models import Q
from rest_framework import decorators, response, status
from drf_spectacular.utils import extend_schema, OpenApiParameter

from app.utils.views import BaseModelViewSet
from ai_agents.models import ChatSession, ChatMessage, BusinessSession, BusinessMessage
from ai_agents.serializers import (
    ChatSessionListSerializer,
    ChatSessionDetailSerializer,
    ChatMessageSerializer,
    BusinessSessionListSerializer,
    BusinessSessionDetailSerializer,
    BusinessMessageSerializer,
)
from ai_agents.filters import ChatSessionFilterSet, BusinessSessionFilterSet
from user.constants import UserRoleChoices


# Roles that can view chat history
MANAGEMENT_ROLES = [
    UserRoleChoices.OWNER,
    UserRoleChoices.PROJECT_MANAGER,
    UserRoleChoices.DESIGN_LEAD,
    UserRoleChoices.PRODUCTION_LEAD,
    UserRoleChoices.PHOTOGRAPHER_LEAD,
]


def filter_chat_sessions(user):
    """
    Filter chat sessions based on user role.

    - OWNER: Can see all chat sessions
    - PROJECT_MANAGER: Can see all chat sessions
    - LEADs: Can see chat sessions where they are involved in the related project
    """
    role = user.role

    # Owner and PM can see everything
    if role in [UserRoleChoices.OWNER, UserRoleChoices.PROJECT_MANAGER]:
        return Q()

    # Leads can see chats related to their projects
    if role in [
        UserRoleChoices.DESIGN_LEAD,
        UserRoleChoices.PRODUCTION_LEAD,
        UserRoleChoices.PHOTOGRAPHER_LEAD
    ]:
        return Q(
            Q(project__tasks__assignee=user) |
            Q(project__tasks__assigned_by=user) |
            Q(project__tasks__assignee__superior=user)
        )

    # Default: no access
    return Q(pk__in=[])


# Define audience lookups for different roles
role_audience_lookups = {
    UserRoleChoices.OWNER: lambda user: Q(),
    UserRoleChoices.PROJECT_MANAGER: lambda user: Q(),
    UserRoleChoices.DESIGN_LEAD: filter_chat_sessions,
    UserRoleChoices.PRODUCTION_LEAD: filter_chat_sessions,
    UserRoleChoices.PHOTOGRAPHER_LEAD: filter_chat_sessions,
}


class ChatSessionViewSet(BaseModelViewSet):
    """
    ViewSet for viewing chat sessions.

    Only accessible to management roles (Owner, PM, Leads).

    Features:
    - List all chat sessions with filters
    - View detailed chat session with messages
    - Filter by client, project, status, date range
    """

    queryset = ChatSession.objects.all().select_related(
        "user", "project"
    ).prefetch_related("messages", "events")

    serializer_class = ChatSessionListSerializer
    filterset_class = ChatSessionFilterSet
    audience_lookups = role_audience_lookups
    search_fields = ["user__name", "user__email", "project__code", "project__name", "session_id"]
    ordering = ["-started_at"]

    # Use different serializer for detail view
    action_serializers = {
        "retrieve": ChatSessionDetailSerializer,
    }

    def get_queryset(self):
        """Filter queryset based on user role."""
        user = self.request.user

        # Check if user has management role
        if user.role not in MANAGEMENT_ROLES:
            # Return empty queryset for non-management users
            return ChatSession.objects.none()

        # Apply role-based filtering
        queryset = super().get_queryset()

        # Owner and PM see all
        if user.role in [UserRoleChoices.OWNER, UserRoleChoices.PROJECT_MANAGER]:
            return queryset

        # Leads see only sessions related to their projects
        return queryset.filter(
            Q(project__tasks__assignee=user) |
            Q(project__tasks__assigned_by=user) |
            Q(project__tasks__assignee__superior=user)
        ).distinct()

    @extend_schema(
        summary="Get messages for a chat session",
        description="Retrieve all messages for a specific chat session",
        responses={200: ChatMessageSerializer(many=True)}
    )
    @decorators.action(detail=True, methods=["get"], url_path="messages")
    def messages(self, request, pk=None):
        """
        Get all messages for a specific chat session.

        Returns messages in chronological order.
        """
        try:
            session = self.get_object()
            messages = ChatMessage.objects.filter(session=session).order_by("sequence_number")
            serializer = ChatMessageSerializer(messages, many=True)
            return response.Response(serializer.data)
        except ChatSession.DoesNotExist:
            return response.Response(
                {"error": "Chat session not found"},
                status=status.HTTP_404_NOT_FOUND
            )

    @extend_schema(
        summary="Get chat statistics",
        description="Get statistics about chat sessions",
        parameters=[
            OpenApiParameter(name="user", description="Filter by user ID", required=False, type=int),
            OpenApiParameter(name="status", description="Filter by status", required=False, type=str),
        ],
    )
    @decorators.action(detail=False, methods=["get"], url_path="statistics")
    def statistics(self, request):
        """
        Get statistics about chat sessions.

        Returns counts by status, project creation rate, etc.
        """
        # Filter based on query params and permissions
        queryset = self.filter_queryset(self.get_queryset())

        # Calculate stats
        total_sessions = queryset.count()
        completed_sessions = queryset.filter(status="completed").count()
        active_sessions = queryset.filter(status="active").count()
        projects_created = queryset.filter(project_created=True).count()

        from django.db.models import Avg

        avg_messages = queryset.aggregate(avg_messages=Avg("message_count"))["avg_messages"] or 0

        stats = {
            "total_sessions": total_sessions,
            "active_sessions": active_sessions,
            "completed_sessions": completed_sessions,
            "abandoned_sessions": queryset.filter(status="abandoned").count(),
            "error_sessions": queryset.filter(status="error").count(),
            "projects_created": projects_created,
            "project_creation_rate": round((projects_created / total_sessions * 100), 2) if total_sessions > 0 else 0,
            "average_messages_per_session": round(avg_messages, 2),
        }

        return response.Response(stats)


# =============================================================================
# Business Session Views
# =============================================================================

# Roles allowed to use the business assistant
BUSINESS_ASSISTANT_ROLES = [
    UserRoleChoices.SUPER_ADMIN,
    UserRoleChoices.ADMIN,
    UserRoleChoices.OWNER,
    UserRoleChoices.PROJECT_MANAGER,
]


class BusinessSessionViewSet(BaseModelViewSet):
    """
    ViewSet for business assistant sessions.

    Users can view their own sessions.
    Managers can view all sessions.
    """

    queryset = BusinessSession.objects.all().select_related(
        "user"
    ).prefetch_related("messages", "operations")

    serializer_class = BusinessSessionListSerializer
    filterset_class = BusinessSessionFilterSet
    search_fields = ["session_id", "user__name", "user__email"]
    ordering = ["-last_activity_at"]

    action_serializers = {
        "retrieve": BusinessSessionDetailSerializer,
    }

    def get_queryset(self):
        """Filter sessions based on user role."""
        user = self.request.user

        # Managers can see all sessions
        if user.role in [UserRoleChoices.OWNER, UserRoleChoices.PROJECT_MANAGER]:
            return super().get_queryset()

        # Regular users can only see their own sessions
        return super().get_queryset().filter(user=user)

    @extend_schema(
        summary="Get messages for a business session",
        description="Retrieve all messages for a specific business session",
        responses={200: BusinessMessageSerializer(many=True)}
    )
    @decorators.action(detail=True, methods=["get"], url_path="messages")
    def messages(self, request, pk=None):
        """Get all messages for a specific business session."""
        try:
            session = self.get_object()
            messages = BusinessMessage.objects.filter(
                session=session
            ).order_by("sequence_number")
            serializer = BusinessMessageSerializer(messages, many=True)
            return response.Response(serializer.data)
        except BusinessSession.DoesNotExist:
            return response.Response(
                {"error": "Business session not found"},
                status=status.HTTP_404_NOT_FOUND
            )
