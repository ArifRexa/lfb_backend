"""
AI Agents Serializers

Serializers for chat sessions and messages.
"""
from rest_framework import serializers
from app.utils.serializers import BaseModelSerializer
from ai_agents.models import ChatSession, ChatMessage, ChatSessionEvent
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
