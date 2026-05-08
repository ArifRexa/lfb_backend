"""
AI Agents Serializers

Serializers for chat sessions and messages.
"""
from rest_framework import serializers
from app.utils.serializers import BaseModelSerializer
from ai_agents.models import (
    Badge,
    BadgeType,
    BadgeResolutionMethod,
    ChatSession,
    ChatMessage,
    ChatSessionEvent,
    BusinessSession,
    BusinessMessage,
    BusinessOperation,
)
from user.serializers import UserBasicInfoSerializer
from project.serializers.project import ProjectMiniSerializer


class ChatMessageSerializer(BaseModelSerializer):
    """Serializer for chat messages."""

    class Meta:
        model = ChatMessage
        fields = [
            "id",
            "role",
            "content",
            "message_type",
            "tool_calls",
            "tool_call_id",
            "metadata",
            "sequence_number",
            "timestamp",
        ]
        read_only_fields = fields


class ChatSessionEventSerializer(BaseModelSerializer):
    """Serializer for chat session events."""

    class Meta:
        model = ChatSessionEvent
        fields = [
            "id",
            "event_type",
            "event_data",
            "description",
            "timestamp",
        ]
        read_only_fields = fields


class ChatSessionListSerializer(BaseModelSerializer):
    """Serializer for chat session list view."""

    representor_serializers = {
        "user": UserBasicInfoSerializer,
        "project": ProjectMiniSerializer,
    }

    class Meta:
        model = ChatSession
        fields = [
            "id",
            "session_id",
            "user",
            "project",
            "agent_type",
            "status",
            "conversation_complete",
            "project_created",
            "message_count",
            "started_at",
            "completed_at",
            "last_activity_at",
        ]
        read_only_fields = fields


class ChatSessionDetailSerializer(BaseModelSerializer):
    """Serializer for chat session detail view with messages."""

    representor_serializers = {
        "user": UserBasicInfoSerializer,
        "project": ProjectMiniSerializer,
    }

    messages = ChatMessageSerializer(many=True, read_only=True)
    events = ChatSessionEventSerializer(many=True, read_only=True)

    class Meta:
        model = ChatSession
        fields = [
            "id",
            "session_id",
            "user",
            "project",
            "agent_type",
            "status",
            "conversation_complete",
            "project_created",
            "message_count",
            "started_at",
            "completed_at",
            "last_activity_at",
            "metadata",
            "messages",
            "events",
        ]
        read_only_fields = fields


# =============================================================================
# Business Assistant Serializers
# =============================================================================


class BusinessMessageSerializer(BaseModelSerializer):
    """Serializer for business assistant messages."""

    class Meta:
        model = BusinessMessage
        fields = [
            "id",
            "role",
            "content",
            "agent_name",
            "tool_calls",
            "tool_call_id",
            "sequence_number",
            "metadata",
            "timestamp",
            "created_at",
        ]
        read_only_fields = fields


class BusinessOperationSerializer(BaseModelSerializer):
    """Serializer for business operations (audit log)."""

    class Meta:
        model = BusinessOperation
        fields = [
            "id",
            "operation_type",
            "agent_name",
            "tool_name",
            "tool_input",
            "tool_output",
            "approval_status",
            "success",
            "error_message",
            "started_at",
            "completed_at",
            "duration_ms",
            "created_at",
        ]
        read_only_fields = fields


class BusinessSessionListSerializer(BaseModelSerializer):
    """Serializer for business session list view."""

    representor_serializers = {
        "user": UserBasicInfoSerializer,
    }

    display_title = serializers.SerializerMethodField()
    last_message_preview = serializers.SerializerMethodField()
    first_user_message = serializers.SerializerMethodField()

    class Meta:
        model = BusinessSession
        fields = [
            "id",
            "session_id",
            "user",
            "status",
            "current_agent",
            "message_count",
            "title",
            "display_title",
            "first_user_message",
            "last_message_preview",
            "is_deleted",
            "started_at",
            "completed_at",
            "last_activity_at",
        ]
        read_only_fields = fields

    def get_display_title(self, obj) -> str:
        """
        Get display title: custom title if set, otherwise auto-generated.
        """
        if obj.title:
            return obj.title
        return obj.generate_title_from_first_message()

    def get_first_user_message(self, obj) -> str | None:
        """Get the first user message (for context)."""
        first_user_msg = obj.messages.filter(role="user").order_by("sequence_number").first()
        if first_user_msg and first_user_msg.content:
            content = first_user_msg.content[:100]
            return content + "..." if len(first_user_msg.content) > 100 else content
        return None

    def get_last_message_preview(self, obj) -> str | None:
        """Get preview of last message."""
        last_message = obj.messages.order_by("-sequence_number").first()
        if last_message and last_message.content:
            content = last_message.content[:80]
            return content + "..." if len(last_message.content) > 80 else content
        return None


class BusinessSessionUpdateSerializer(BaseModelSerializer):
    """Serializer for updating business session (title only)."""

    class Meta:
        model = BusinessSession
        fields = [
            "id",
            "session_id",
            "title",
        ]
        read_only_fields = ["id", "session_id"]


class BusinessSessionDetailSerializer(BaseModelSerializer):
    """Serializer for business session detail view with messages."""

    representor_serializers = {
        "user": UserBasicInfoSerializer,
    }

    messages = BusinessMessageSerializer(many=True, read_only=True)
    operations = BusinessOperationSerializer(many=True, read_only=True)
    display_title = serializers.SerializerMethodField()

    class Meta:
        model = BusinessSession
        fields = [
            "id",
            "session_id",
            "user",
            "status",
            "current_agent",
            "message_count",
            "title",
            "display_title",
            "is_deleted",
            "started_at",
            "completed_at",
            "last_activity_at",
            "metadata",
            "messages",
            "operations",
        ]
        read_only_fields = fields

    def get_display_title(self, obj) -> str:
        """Get display title: custom title if set, otherwise auto-generated."""
        if obj.title:
            return obj.title
        return obj.generate_title_from_first_message()


# ---------------------------------------------------------------------------
# Badge serializers
# ---------------------------------------------------------------------------


class BadgeListSerializer(BaseModelSerializer):
    representor_serializers = {
        "owner": UserBasicInfoSerializer,
        "escalated_to": UserBasicInfoSerializer,
    }
    parent_object_display = serializers.SerializerMethodField()
    resolution_options = serializers.SerializerMethodField()
    recommended_agent = serializers.SerializerMethodField()
    remediation_hint = serializers.SerializerMethodField()
    routed_to = serializers.SerializerMethodField()

    class Meta:
        model = Badge
        fields = [
            "id",
            "badge_type",
            "description",
            "rule_key",
            "owner",
            "routed_to",
            "resolved_at",
            "resolution_method",
            "escalated",
            "content_type",
            "object_id",
            "parent_object_display",
            "suggested_action",
            "suggested_tool",
            "resolution_options",
            "recommended_agent",
            "remediation_hint",
        ]
        read_only_fields = fields
        ignore_always_exclude_fields = ["created_at"]

    def get_routed_to(self, obj) -> list:
        """Every user who should see this badge — primary owner first.

        Spec: "Multiple people can see the same badge. When one person
        resolves a shared critical badge, others get a Slack DM."
        """
        return [
            {
                "id": u.id,
                "name": u.name,
                "email": u.email,
                "role": u.role,
                "role_display": u.get_role_display() if hasattr(u, "get_role_display") else u.role,
            }
            for u in obj.routed_to.all()
        ]

    def get_parent_object_display(self, obj) -> dict:
        ct = obj.content_type
        return {
            "type": ct.model,
            "app": ct.app_label,
            "id": obj.object_id,
            "str": str(obj.parent_object) if obj.parent_object else None,
        }

    def get_resolution_options(self, obj) -> list:
        """Multiple-choice options the user can pick to close the badge.

        Computed from the rule registry at read time — no DB column. Empty
        list for resolved badges and for legacy/manual badges whose rule has
        no options configured."""
        if obj.is_resolved:
            return []
        from ai_agents.services.badge_rules import get_options_for_rule

        options = get_options_for_rule(obj.rule_key)
        # Strip handler internals — frontend only needs key/label/args_schema.
        return [
            {
                "key": opt["key"],
                "label": opt["label"],
                "args_schema": opt.get("args_schema", []),
            }
            for opt in options
        ]

    def get_recommended_agent(self, obj) -> str | None:
        """Agent registry key the supervisor should delegate to if the user
        wants Bravo to handle this badge. Used by FE 'Ask Bravo' buttons
        and by the supervisor's handoff routing."""
        from ai_agents.services.badge_rules import get_rule_metadata
        return get_rule_metadata(obj.rule_key)["recommended_agent"]

    def get_remediation_hint(self, obj) -> str | None:
        """One-line action hint for the assignee or the LLM. Renders in
        the badge tooltip / hover card on the frontend."""
        from ai_agents.services.badge_rules import get_rule_metadata
        return get_rule_metadata(obj.rule_key)["remediation_hint"]


class BadgeDetailSerializer(BadgeListSerializer):
    class Meta(BadgeListSerializer.Meta):
        fields = BadgeListSerializer.Meta.fields + [
            "resolution_note",
            "escalated_at",
            "escalated_to",
        ]
        read_only_fields = fields


class BadgeResolveSerializer(serializers.Serializer):
    resolution_note = serializers.CharField(required=False, default="", allow_blank=True)
    resolution_method = serializers.ChoiceField(
        choices=BadgeResolutionMethod.choices,
        default=BadgeResolutionMethod.HUMAN,
    )


class BadgeApplyOptionSerializer(serializers.Serializer):
    """Payload for POST /badges/{id}/apply_option/.

    The handler-specific fields ride inside ``args`` as a free-form dict —
    they're validated against the option's args_schema by the dispatcher.
    """
    option_key = serializers.CharField()
    args = serializers.DictField(required=False, default=dict)


class BadgeEscalateSerializer(serializers.Serializer):
    escalate_to = serializers.IntegerField(
        help_text="User ID who should receive the escalation",
    )
    reason = serializers.CharField(
        required=False, default="", allow_blank=True,
        help_text="Optional note appended to resolution_note as [escalation reason]",
    )
