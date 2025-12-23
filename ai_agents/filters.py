"""
AI Agents Filters

Filterset for chat sessions.
"""
from django_filters import rest_framework as filters
from app.utils.filters import BaseModelFilterSet
from ai_agents.models import ChatSession


class ChatSessionFilterSet(BaseModelFilterSet):
    """Filter for ChatSession model."""

    # Filter by user (client)
    user = filters.NumberFilter(field_name="user__id", label="User ID")
    user_email = filters.CharFilter(field_name="user__email", lookup_expr="icontains", label="User Email")
    user_name = filters.CharFilter(field_name="user__name", lookup_expr="icontains", label="User Name")

    # Filter by project
    project = filters.NumberFilter(field_name="project__id", label="Project ID")
    project_code = filters.CharFilter(field_name="project__code", lookup_expr="icontains", label="Project Code")

    # Filter by status
    status = filters.ChoiceFilter(
        choices=[
            ("active", "Active"),
            ("completed", "Completed"),
            ("abandoned", "Abandoned"),
            ("error", "Error"),
        ],
        label="Session Status"
    )

    # Filter by project creation
    project_created = filters.BooleanFilter(label="Project Created")
    conversation_complete = filters.BooleanFilter(label="Conversation Complete")

    # Date range filters
    started_after = filters.DateTimeFilter(field_name="started_at", lookup_expr="gte", label="Started After")
    started_before = filters.DateTimeFilter(field_name="started_at", lookup_expr="lte", label="Started Before")

    class Meta:
        model = ChatSession
        fields = [
            "user",
            "user_email",
            "user_name",
            "project",
            "project_code",
            "status",
            "project_created",
            "conversation_complete",
            "agent_type",
            "started_after",
            "started_before",
        ]
