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


# =============================================================================
# Business Assistant Models (Multi-Agent Automation)
# =============================================================================


class BusinessSession(ModelMixin):
    """
    Session for the business automation assistant.

    Tracks multi-agent conversations with support for agent handoffs,
    status streaming, and operation auditing.
    """

    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        COMPLETED = "completed", "Completed"
        ABANDONED = "abandoned", "Abandoned"
        ERROR = "error", "Error"

    session_id = models.CharField(
        max_length=255,
        unique=True,
        db_index=True,
    )

    user = models.ForeignKey(
        "user.User",
        on_delete=models.CASCADE,
        related_name="business_sessions",
    )

    # Custom title for the session (editable by user)
    title = models.CharField(
        max_length=255,
        blank=True,
        null=True,
        help_text="Custom title for this chat session"
    )

    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.ACTIVE,
    )

    # Soft delete flag
    is_deleted = models.BooleanField(
        default=False,
        help_text="Soft delete flag - session is hidden but data preserved"
    )

    # Track which agent is currently active
    current_agent = models.CharField(
        max_length=100,
        default="supervisor",
    )

    message_count = models.PositiveIntegerField(default=0)

    started_at = models.DateTimeField(auto_now_add=True)
    last_activity_at = models.DateTimeField(auto_now=True)
    completed_at = models.DateTimeField(null=True, blank=True)

    # Flexible metadata for state, context, etc.
    metadata = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["user", "-created_at"]),
            models.Index(fields=["status", "-created_at"]),
            models.Index(
                fields=["is_deleted", "-created_at"],
                name="ai_agents_b_is_dele_da9294_idx"
            ),
        ]

    def __str__(self):
        if self.title:
            return f"BusinessSession: {self.title[:30]}..."
        return f"BusinessSession {self.session_id[:8]}..."

    def generate_title_from_first_message(self) -> str:
        """Generate a title from the first user message."""
        first_user_msg = self.messages.filter(role="user").order_by("sequence_number").first()
        if first_user_msg and first_user_msg.content:
            content = first_user_msg.content.strip().split('\n')[0]
            if len(content) > 50:
                return content[:47] + "..."
            return content
        return f"Chat on {self.started_at.strftime('%b %d, %Y')}"


class BusinessMessage(ModelMixin):
    """
    Message in a business assistant conversation.

    Tracks which agent generated the message for multi-agent support.
    """

    class Role(models.TextChoices):
        USER = "user", "User"
        ASSISTANT = "assistant", "Assistant"
        SYSTEM = "system", "System"
        TOOL = "tool", "Tool"

    session = models.ForeignKey(
        BusinessSession,
        on_delete=models.CASCADE,
        related_name="messages",
    )

    role = models.CharField(max_length=20, choices=Role.choices)
    content = models.TextField(blank=True, default="")

    # Which agent generated this message (for multi-agent tracking)
    agent_name = models.CharField(max_length=100, blank=True, null=True)

    # Tool call tracking
    tool_calls = models.JSONField(default=list, blank=True)
    tool_call_id = models.CharField(max_length=255, blank=True, null=True)

    sequence_number = models.PositiveIntegerField()
    metadata = models.JSONField(default=dict, blank=True)
    timestamp = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["session", "sequence_number"]
        indexes = [
            models.Index(fields=["session", "sequence_number"]),
            models.Index(fields=["agent_name", "-timestamp"]),
        ]

    def __str__(self):
        preview = self.content[:40] + "..." if len(self.content) > 40 else self.content
        return f"[{self.agent_name or 'system'}] {self.role}: {preview}"


class BusinessOperation(ModelMixin):
    """
    Audit log for operations performed by agents.

    Captures tool calls, agent handoffs, and approval requests
    for audit trail, debugging, and potential redo capability.
    """

    class OperationType(models.TextChoices):
        TOOL_CALL = "tool_call", "Tool Call"
        AGENT_HANDOFF = "agent_handoff", "Agent Handoff"
        APPROVAL_REQUEST = "approval_request", "Approval Request"
        APPROVAL_RESPONSE = "approval_response", "Approval Response"

    class ApprovalStatus(models.TextChoices):
        NOT_REQUIRED = "not_required", "Not Required"
        PENDING = "pending", "Pending"
        APPROVED = "approved", "Approved"
        REJECTED = "rejected", "Rejected"

    session = models.ForeignKey(
        BusinessSession,
        on_delete=models.CASCADE,
        related_name="operations",
    )

    operation_type = models.CharField(
        max_length=30,
        choices=OperationType.choices,
    )

    agent_name = models.CharField(max_length=100)

    # Tool execution details
    tool_name = models.CharField(max_length=100, blank=True, null=True)
    tool_input = models.JSONField(default=dict, blank=True)
    tool_output = models.JSONField(default=dict, blank=True)

    # Human-in-the-loop approval
    approval_status = models.CharField(
        max_length=20,
        choices=ApprovalStatus.choices,
        default=ApprovalStatus.NOT_REQUIRED,
    )
    approved_by = models.ForeignKey(
        "user.User",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )

    # Timing
    started_at = models.DateTimeField(auto_now_add=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    duration_ms = models.PositiveIntegerField(null=True, blank=True)

    # Result
    success = models.BooleanField(default=True)
    error_message = models.TextField(blank=True)

    class Meta:
        ordering = ["session", "-started_at"]
        indexes = [
            models.Index(fields=["session", "-started_at"]),
            models.Index(fields=["tool_name", "-started_at"]),
            models.Index(fields=["approval_status"]),
        ]

    def __str__(self):
        name = self.tool_name or self.agent_name
        return f"{self.operation_type}: {name}"


class UserContext(ModelMixin):
    """
    Per-user context store. One row per user; all key-value pairs in context_data.
    Persists across sessions. Used for any user-related context usable in any session.
    Keys are freeform (e.g. 'project_codes', 'default_filters').
    """
    user = models.OneToOneField(
        "user.User",
        on_delete=models.CASCADE,
        related_name="context_store",
    )
    context_data = models.JSONField(
        default=dict,
        blank=True,
        help_text="Key-value store for any user context. Keys are freeform (e.g. 'project_codes', 'default_filters').",
    )

    class Meta:
        verbose_name_plural = "User context stores"

    def __str__(self):
        return f"UserContext for {self.user_id}"
