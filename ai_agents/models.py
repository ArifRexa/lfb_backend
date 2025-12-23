"""
AI Agents Models

Database models for storing AI chatbot conversations and sessions.
"""

from django.db import models
from app.utils.mixins.models import ModelMixin
from project.models import Project


class ChatSession(ModelMixin):
    """
    Represents a chatbot conversation session.

    A session contains multiple messages and tracks the overall
    conversation state and outcome.
    """

    session_id = models.CharField(
        max_length=255,
        unique=True,
        db_index=True,
        help_text="Unique session identifier (UUID)"
    )

    user = models.ForeignKey(
        "user.User",
        on_delete=models.CASCADE,
        related_name="chat_sessions",
        help_text="User who owns this session"
    )

    project = models.ForeignKey(
        Project,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="chat_sessions",
        help_text="Project created from this session (if completed)"
    )

    agent_type = models.CharField(
        max_length=100,
        default="professional_project_manager",
        help_text="Type of agent used for this session"
    )

    status = models.CharField(
        max_length=50,
        choices=[
            ("active", "Active"),
            ("completed", "Completed"),
            ("abandoned", "Abandoned"),
            ("error", "Error"),
        ],
        default="active",
        help_text="Current status of the session"
    )

    conversation_complete = models.BooleanField(
        default=False,
        help_text="Whether conversation reached completion (user confirmed)"
    )

    project_created = models.BooleanField(
        default=False,
        help_text="Whether a project was successfully created"
    )

    message_count = models.PositiveIntegerField(
        default=0,
        help_text="Total number of messages in this session"
    )

    started_at = models.DateTimeField(
        auto_now_add=True,
        help_text="When the session started"
    )

    completed_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="When the session was completed"
    )

    last_activity_at = models.DateTimeField(
        auto_now=True,
        help_text="Last activity timestamp"
    )

    metadata = models.JSONField(
        default=dict,
        blank=True,
        help_text="Additional session metadata (extracted info, state, etc.)"
    )

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["user", "-created_at"]),
            models.Index(fields=["status", "-created_at"]),
            models.Index(fields=["project"]),
        ]

    def __str__(self):
        return f"Session {self.session_id} ({self.user.username if self.user else 'Unknown'})"


class ChatMessage(ModelMixin):
    """
    Represents a single message in a chatbot conversation.

    Stores both user and AI messages with full content and metadata.
    """

    session = models.ForeignKey(
        ChatSession,
        on_delete=models.CASCADE,
        related_name="messages",
        help_text="Session this message belongs to"
    )

    role = models.CharField(
        max_length=20,
        choices=[
            ("user", "User"),
            ("assistant", "Assistant"),
            ("system", "System"),
            ("tool", "Tool"),
        ],
        help_text="Who sent this message"
    )

    content = models.TextField(
        blank=True,
        default="",
        help_text="Message content (can be empty for tool calls)"
    )

    message_type = models.CharField(
        max_length=50,
        default="text",
        help_text="Type of message (text, tool_call, tool_result, etc.)"
    )

    tool_calls = models.JSONField(
        default=list,
        blank=True,
        help_text="Tool calls made in this message (for assistant messages)"
    )

    tool_call_id = models.CharField(
        max_length=255,
        blank=True,
        null=True,
        help_text="Tool call ID (for tool result messages)"
    )

    metadata = models.JSONField(
        default=dict,
        blank=True,
        help_text="Additional message metadata"
    )

    sequence_number = models.PositiveIntegerField(
        help_text="Order of this message in the conversation"
    )

    timestamp = models.DateTimeField(
        auto_now_add=True,
        help_text="When this message was created"
    )

    class Meta:
        ordering = ["session", "sequence_number"]
        indexes = [
            models.Index(fields=["session", "sequence_number"]),
            models.Index(fields=["role", "created_at"]),
        ]

    def __str__(self):
        content_preview = self.content[:50] + "..." if len(self.content) > 50 else self.content
        return f"{self.role}: {content_preview}"


class ChatSessionEvent(ModelMixin):
    """
    Tracks important events in a chat session.

    Examples: session started, tool called, project created, error occurred, etc.
    """

    session = models.ForeignKey(
        ChatSession,
        on_delete=models.CASCADE,
        related_name="events",
        help_text="Session this event belongs to"
    )

    event_type = models.CharField(
        max_length=100,
        choices=[
            ("session_started", "Session Started"),
            ("session_completed", "Session Completed"),
            ("session_reset", "Session Reset"),
            ("tool_called", "Tool Called"),
            ("extraction_performed", "Data Extraction Performed"),
            ("project_created", "Project Created"),
            ("error_occurred", "Error Occurred"),
            ("user_disconnected", "User Disconnected"),
        ],
        help_text="Type of event"
    )

    event_data = models.JSONField(
        default=dict,
        blank=True,
        help_text="Event-specific data"
    )

    description = models.TextField(
        blank=True,
        help_text="Human-readable description of the event"
    )

    timestamp = models.DateTimeField(
        auto_now_add=True,
        help_text="When this event occurred"
    )

    class Meta:
        ordering = ["session", "timestamp"]
        indexes = [
            models.Index(fields=["session", "timestamp"]),
            models.Index(fields=["event_type", "timestamp"]),
        ]

    def __str__(self):
        return f"{self.event_type} at {self.timestamp}"
