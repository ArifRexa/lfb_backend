"""
AI Agents Serializers

Serializers for chat sessions and messages.
"""
from rest_framework import serializers
from app.utils.serializers import BaseModelSerializer
from ai_agents.models import (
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

    title = serializers.SerializerMethodField()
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
            "first_user_message",
            "last_message_preview",
            "started_at",
            "completed_at",
            "last_activity_at",
        ]
        read_only_fields = fields

    def get_title(self, obj):
        """
        Generate a session title from the first user message.
        Falls back to date-based title if no user message found.
        """
        # Find first user message
        first_user_msg = obj.messages.filter(role="user").order_by("sequence_number").first()
        if first_user_msg and first_user_msg.content:
            # Clean up and truncate
            content = first_user_msg.content.strip()
            # Remove markdown and limit to first line
            content = content.split('\n')[0]
            if len(content) > 50:
                return content[:47] + "..."
            return content

        # Fallback to date-based title
        return f"Chat on {obj.started_at.strftime('%b %d, %Y')}"

    def get_first_user_message(self, obj):
        """Get the first user message (for context)."""
        first_user_msg = obj.messages.filter(role="user").order_by("sequence_number").first()
        if first_user_msg and first_user_msg.content:
            content = first_user_msg.content[:100]
            return content + "..." if len(first_user_msg.content) > 100 else content
        return None

    def get_last_message_preview(self, obj):
        """Get preview of last message."""
        last_message = obj.messages.order_by("-sequence_number").first()
        if last_message and last_message.content:
            content = last_message.content[:80]
            return content + "..." if len(last_message.content) > 80 else content
        return None


class BusinessSessionDetailSerializer(BaseModelSerializer):
    """Serializer for business session detail view with messages."""

    representor_serializers = {
        "user": UserBasicInfoSerializer,
    }

    messages = BusinessMessageSerializer(many=True, read_only=True)
    operations = BusinessOperationSerializer(many=True, read_only=True)

    class Meta:
        model = BusinessSession
        fields = [
            "id",
            "session_id",
            "user",
            "status",
            "current_agent",
            "message_count",
            "started_at",
            "completed_at",
            "last_activity_at",
            "metadata",
            "messages",
            "operations",
        ]
        read_only_fields = fields
