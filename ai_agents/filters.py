"""
AI Agents Filters

Filterset for chat sessions.
"""
from django_filters import rest_framework as filters
from app.utils.filters import BaseModelFilterSet
from ai_agents.models import Badge, ChatSession, BusinessSession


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


class BusinessSessionFilterSet(BaseModelFilterSet):
    """Filter for BusinessSession model."""

    # Filter by user
    user = filters.NumberFilter(field_name="user__id", label="User ID")
    user_email = filters.CharFilter(
        field_name="user__email", lookup_expr="icontains", label="User Email"
    )
    user_name = filters.CharFilter(
        field_name="user__name", lookup_expr="icontains", label="User Name"
    )

    # Filter by status
    status = filters.ChoiceFilter(
        choices=BusinessSession.Status.choices,
        label="Session Status"
    )

    # Filter by current agent
    current_agent = filters.CharFilter(
        field_name="current_agent", lookup_expr="icontains", label="Current Agent"
    )

    # Filter by title
    title = filters.CharFilter(
        field_name="title", lookup_expr="icontains", label="Title"
    )

    # Filter by soft delete status
    is_deleted = filters.BooleanFilter(label="Is Deleted")

    # Date range filters
    started_after = filters.DateTimeFilter(
        field_name="started_at", lookup_expr="gte", label="Started After"
    )
    started_before = filters.DateTimeFilter(
        field_name="started_at", lookup_expr="lte", label="Started Before"
    )

    class Meta:
        model = BusinessSession
        fields = [
            "user",
            "user_email",
            "user_name",
            "status",
            "current_agent",
            "title",
            "is_deleted",
            "started_after",
            "started_before",
        ]


class BadgeFilterSet(BaseModelFilterSet):
    """Filter for Badge model."""

    badge_type = filters.ChoiceFilter(
        choices=[
            ("blocking", "Blocking"),
            ("warning", "Warning"),
            ("info", "Info"),
            ("bravo", "Bravo Can Help"),
        ],
        label="Badge Type",
    )
    owner = filters.NumberFilter(field_name="owner__id", label="Owner ID")
    resolved = filters.BooleanFilter(
        method="filter_resolved", label="Resolved"
    )
    rule_key = filters.CharFilter(
        field_name="rule_key", lookup_expr="exact", label="Rule Key"
    )
    content_type = filters.CharFilter(
        method="filter_content_type",
        label="Content Type (model name like 'task' or numeric ID)",
    )
    object_id = filters.NumberFilter(
        field_name="object_id", label="Object ID"
    )
    escalated = filters.BooleanFilter(
        field_name="escalated", label="Escalated"
    )

    class Meta:
        model = Badge
        fields = [
            "badge_type",
            "owner",
            "resolved",
            "rule_key",
            "content_type",
            "object_id",
            "escalated",
        ]

    def filter_resolved(self, queryset, name, value):
        if value is True:
            return queryset.filter(resolved_at__isnull=False)
        return queryset.filter(resolved_at__isnull=True)

    def filter_content_type(self, queryset, name, value):
        """Accept either a numeric ContentType ID or a model name (e.g. 'task')."""
        if value is None or value == "":
            return queryset
        if str(value).isdigit():
            return queryset.filter(content_type_id=int(value))
        from django.contrib.contenttypes.models import ContentType

        try:
            ct = ContentType.objects.get(model=str(value).lower())
        except ContentType.DoesNotExist:
            return queryset.none()
        return queryset.filter(content_type=ct)
