"""
AI Agents Models

Database models for storing AI chatbot conversations and sessions.
"""

from decimal import Decimal

from django.contrib.contenttypes.fields import GenericForeignKey
from django.contrib.contenttypes.models import ContentType
from django.db import models
from app.utils.mixins.models import ModelMixin
from ai_agents.constants import ActionTypeChoices
from project.constants import TaskComplexityChoices, TaskTypeChoices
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

    # Scope isolates sessions by context: 'global', 'project:42', 'co:419',
    # 'client:hb', 'inbox:<hash>', 'slack:C...'
    scope = models.CharField(
        max_length=100,
        default="global",
        db_index=True,
        help_text="Session scope key — 'global', 'project:42', 'co:419', 'client:hb', etc.",
    )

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
            models.Index(fields=["user", "scope", "status"]),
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


# =============================================================================
# Bravo Workflow Engine Models
# =============================================================================


class WorkflowDraft(ModelMixin):
    """
    Persists in-progress Bravo workflows for resume capability.

    Tracks workflow state across steps so workflows can be resumed if
    the user disconnects or switches sessions.

    Throttle — soft thumbs-up lifecycle:
      in_progress → pm_approved → owner_committed
    """

    class Status(models.TextChoices):
        IN_PROGRESS = "in_progress", "In Progress"
        PM_APPROVED = "pm_approved", "PM Approved"
        OWNER_COMMITTED = "owner_committed", "Owner Committed"
        COMPLETED = "completed", "Completed"
        ABANDONED = "abandoned", "Abandoned"

    session = models.ForeignKey(
        BusinessSession,
        on_delete=models.CASCADE,
        related_name="workflow_drafts",
    )

    workflow_type = models.CharField(
        max_length=100,
        help_text="Workflow identifier, e.g. 'create_client', 'prepare_proposal'",
    )

    current_step = models.CharField(
        max_length=100,
        help_text="Currently active step in the workflow",
    )

    completed_steps = models.JSONField(
        default=list,
        blank=True,
        help_text="List of step names already completed",
    )

    collected_entities = models.JSONField(
        default=dict,
        blank=True,
        help_text="Data gathered so far (resolved names, IDs, etc.)",
    )

    unresolved_ambiguities = models.JSONField(
        default=list,
        blank=True,
        help_text="Questions still pending for the user",
    )

    draft_payload = models.JSONField(
        default=dict,
        blank=True,
        help_text="The object being built (e.g. client record, proposal)",
    )

    pending_writes = models.JSONField(
        default=list,
        blank=True,
        help_text="Collected write operations for atomic execution",
    )

    status = models.CharField(
        max_length=32,
        choices=Status.choices,
        default=Status.IN_PROGRESS,
    )

    abandoned_reason = models.CharField(
        max_length=100,
        blank=True,
        help_text="Why this workflow was abandoned (timeout, user_cancelled, error)",
    )

    expires_at = models.DateTimeField(
        help_text="Auto-cleanup deadline (default: created_at + 7 days)",
    )

    # Entity lock tracking
    locked_entity_type = models.CharField(
        max_length=50,
        blank=True,
        help_text="Entity type being locked (e.g. 'client', 'proposal')",
    )
    locked_entity_id = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text="ID of the locked entity",
    )

    # Soft thumbs-up audit - Throttle
    pm_approved_by = models.ForeignKey(
        "user.User",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="pm_approved_workflow_drafts",
        help_text="PM who soft-approved this draft plan",
    )
    pm_approved_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="When the PM soft-approved this draft",
    )
    owner_committed_by = models.ForeignKey(
        "user.User",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="owner_committed_workflow_drafts",
        help_text="Owner who committed the draft into real Tasks",
    )
    owner_committed_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="When the draft was committed into real Tasks",
    )

    class Meta:
        ordering = ["-updated_at"]
        indexes = [
            models.Index(fields=["session", "-updated_at"]),
            models.Index(fields=["status", "expires_at"]),
            models.Index(fields=["workflow_type", "status"]),
        ]

    def __str__(self):
        return f"WorkflowDraft({self.workflow_type}, step={self.current_step}, {self.status})"


class BravoAuditEvent(ModelMixin):
    """
    Complete audit trail of every Bravo workflow action.

    Extends BusinessOperation (which tracks individual tool calls) by tracking
    higher-level workflow events: start, step completion, confirmation, errors.
    """

    session = models.ForeignKey(
        BusinessSession,
        on_delete=models.CASCADE,
        related_name="audit_events",
    )

    # What happened
    event_type = models.CharField(
        max_length=50,
        help_text="Event type: workflow_started, step_completed, entity_resolved, "
        "action_proposed, user_confirmed, action_executed, error",
    )

    workflow_type = models.CharField(
        max_length=100,
        blank=True,
        help_text="Workflow identifier (e.g. 'create_client')",
    )

    # Context
    input_request = models.TextField(
        blank=True,
        help_text="Original user request that triggered this event",
    )

    resolved_entities = models.JSONField(
        default=dict,
        blank=True,
        help_text="Entities resolved during this event (e.g. client_id, project_id)",
    )

    sources_referenced = models.JSONField(
        default=list,
        blank=True,
        help_text="Data sources used (e.g. 'client_table', 'email_search')",
    )

    # Action details
    action_proposed = models.JSONField(
        default=dict,
        blank=True,
        help_text="What action was proposed to the user",
    )

    user_confirmation = models.CharField(
        max_length=20,
        blank=True,
        help_text="User's response: approved, rejected, edited",
    )

    action_executed = models.JSONField(
        default=dict,
        blank=True,
        help_text="What action was actually executed",
    )

    # Result
    outputs = models.JSONField(
        default=dict,
        blank=True,
        help_text="Results of the action (e.g. created entity IDs)",
    )

    error_message = models.TextField(
        blank=True,
        help_text="Error details if the action failed",
    )

    # Cost tracking
    llm_calls_count = models.PositiveIntegerField(
        default=0,
        help_text="Number of LLM calls made during this event",
    )

    llm_tokens_input = models.PositiveIntegerField(
        default=0,
        help_text="Total input tokens consumed",
    )

    llm_tokens_output = models.PositiveIntegerField(
        default=0,
        help_text="Total output tokens consumed",
    )

    estimated_cost_usd = models.DecimalField(
        max_digits=8,
        decimal_places=6,
        default=0,
        help_text="Estimated LLM cost in USD",
    )

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["session", "-created_at"]),
            models.Index(fields=["workflow_type", "-created_at"]),
            models.Index(fields=["event_type", "-created_at"]),
        ]

    def __str__(self):
        return f"BravoAuditEvent({self.event_type}, workflow={self.workflow_type})"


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


# ---------------------------------------------------------------------------
# Badge System (WF13) — operational alerts for missing/wrong data
# ---------------------------------------------------------------------------


class BadgeType(models.TextChoices):
    BLOCKING = "blocking", "Blocking"
    WARNING = "warning", "Warning"
    INFO = "info", "Info"
    BRAVO_CAN_HELP = "bravo", "Bravo Can Help"


class BadgeResolutionMethod(models.TextChoices):
    HUMAN = "human", "Human"
    AUTO = "auto", "Automatic"
    BRAVO = "bravo", "Bravo Assisted"


class Badge(ModelMixin):
    """
    First-class object representing something missing, wrong, or needing attention.

    Attached to ANY model via GenericForeignKey (Project, Task, PO, Invoice, etc.).
    Each Badge has exactly ONE owner responsible for resolving it.
    Blocking badges prevent stage transitions on the parent object.
    """

    badge_type = models.CharField(
        max_length=16,
        choices=BadgeType.choices,
        db_index=True,
    )

    # GenericFK to parent object
    content_type = models.ForeignKey(
        ContentType,
        on_delete=models.CASCADE,
        related_name="badges",
    )
    object_id = models.PositiveIntegerField()
    parent_object = GenericForeignKey("content_type", "object_id")

    # Badge details
    description = models.TextField(
        help_text="Human-readable description of what's missing/wrong",
    )
    rule_key = models.CharField(
        max_length=64,
        help_text="Machine key for the rule that created this badge (e.g. 'co_no_in_hands_date')",
        db_index=True,
    )

    # Ownership — exactly ONE person
    owner = models.ForeignKey(
        "user.User",
        on_delete=models.CASCADE,
        related_name="owned_badges",
    )

    # Resolution
    resolved_at = models.DateTimeField(null=True, blank=True)
    resolution_method = models.CharField(
        max_length=16,
        choices=BadgeResolutionMethod.choices,
        null=True,
        blank=True,
    )
    resolution_note = models.TextField(blank=True)
    resolution_data = models.JSONField(
        default=dict,
        blank=True,
        help_text="Structured resolution outcome. Keys: 'action' (data_is_correct, not_duplicate, merged, renamed, forwarded, etc.), plus action-specific payload.",
    )

    # Escalation
    escalated = models.BooleanField(default=False)
    escalated_at = models.DateTimeField(null=True, blank=True)
    escalated_to = models.ForeignKey(
        "user.User",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="escalated_badges",
    )

    # Multi-user routing per spec ("Routes to: Jana, Jacqueline").
    # `owner` stays the primary single-user owner for legacy code paths;
    # `routed_to` lists every user who should see this badge in their queue.
    # Resolves are visible to all routed users.
    routed_to = models.ManyToManyField(
        "user.User",
        blank=True,
        related_name="routed_badges",
        help_text="All users who should see this badge (owner is included).",
    )

    # Bravo suggestion (for BRAVO_CAN_HELP type)
    suggested_action = models.TextField(
        blank=True,
        help_text="What Bravo suggests to resolve this",
    )
    suggested_tool = models.CharField(
        max_length=128,
        blank=True,
        help_text="Tool Bravo would use to resolve this",
    )

    # Snooze — badge stays open but hidden from queue until this timestamp
    snoozed_until = models.DateTimeField(
        null=True,
        blank=True,
        help_text="Hide this badge from the active queue until this time",
    )
    snooze_count = models.PositiveSmallIntegerField(
        default=0,
        help_text="Number of times this badge has been snoozed (max 2 per spec)",
    )

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["content_type", "object_id"]),
            models.Index(fields=["owner", "badge_type", "resolved_at"]),
            models.Index(fields=["resolved_at"]),
            models.Index(fields=["rule_key", "content_type", "object_id"]),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["rule_key", "content_type", "object_id"],
                condition=models.Q(resolved_at__isnull=True),
                name="unique_open_badge_per_rule_object",
            ),
        ]

    def __str__(self):
        status = "OPEN" if not self.resolved_at else "RESOLVED"
        return f"[{self.badge_type.upper()}] {self.description[:50]} ({status})"

    @property
    def is_resolved(self):
        return self.resolved_at is not None

    @property
    def is_blocking(self):
        return self.badge_type == BadgeType.BLOCKING and not self.is_resolved

    @property
    def hours_open(self):
        if self.is_resolved:
            return 0
        from django.utils import timezone
        delta = timezone.now() - self.created_at
        return delta.total_seconds() / 3600

    @property
    def needs_escalation(self):
        """Blocking badges unresolved >48 hours need escalation."""
        return (
            self.badge_type == BadgeType.BLOCKING
            and not self.is_resolved
            and not self.escalated
            and self.hours_open >= 48
        )

    def resolve(self, method="human", note="", *, recheck_parent=True, manual_dismiss=False):
        """Resolve this badge."""
        from django.utils import timezone
        self.resolved_at = timezone.now()
        self.resolution_method = method
        self.resolution_note = note
        update_fields = [
            "resolved_at", "resolution_method", "resolution_note", "updated_at",
        ]
        if manual_dismiss:
            data = dict(self.resolution_data or {})
            data["manual_dismiss"] = True
            self.resolution_data = data
            update_fields.append("resolution_data")
        self.save(update_fields=update_fields)
        if method == "human" and recheck_parent:
            self._schedule_parent_recheck()
        if method in ("human", "bravo"):
            self._update_gamification_stats()

    @staticmethod
    def compute_snooze_until(duration="24h", custom_until=None):
        """Return the datetime a badge should reappear after snooze."""
        from datetime import timedelta
        from django.utils import timezone

        now = timezone.now()
        if duration == "4h":
            return now + timedelta(hours=4)
        if duration == "24h":
            return now + timedelta(hours=24)
        if duration == "3d":
            return now + timedelta(days=3)
        if duration == "custom":
            return custom_until
        raise ValueError(f"Unknown snooze duration: {duration}")

    def _schedule_parent_recheck(self):
        """Queue badge re-evaluation for the parent object after a human resolve.

        If the data gap still exists (user clicked resolved without fixing anything),
        the engine will recreate the badge once this fires after the transaction commits.
        """
        import logging
        _log = logging.getLogger(__name__)
        try:
            app_label = self.content_type.app_label
            model_name = self.content_type.model
            object_id = self.object_id

            def _dispatch():
                try:
                    from ai_agents.tasks import evaluate_badges_for_object
                    evaluate_badges_for_object.delay(
                        app_label, model_name, object_id, timing="real-time",
                    )
                except Exception:
                    _log.exception(
                        "Failed to schedule parent re-check for badge %s", self.pk
                    )

            from django.db import transaction as _tx
            _tx.on_commit(_dispatch)
        except Exception:
            pass

    def _update_gamification_stats(self):
        """Update persisted XP, level, and streak for the badge owner."""
        import logging
        from datetime import timedelta as _td
        _log = logging.getLogger(__name__)
        try:
            from django.utils import timezone as _tz
            xp_weights = {"blocking": 20, "warning": 15, "info": 10, "bravo": 10}
            xp_gain = xp_weights.get(self.badge_type, 10)
            today = _tz.localdate()

            stats, _ = UserBadgeStats.objects.get_or_create(user=self.owner)
            old_level = stats.level

            stats.xp_total += xp_gain
            stats.total_resolved += 1
            stats.level = max(1, min(20, (stats.total_resolved // 10) + 1))

            if stats.last_resolved_date == today:
                pass  # same day, streak unchanged
            elif stats.last_resolved_date and stats.last_resolved_date == today - _td(days=1):
                stats.streak_days += 1
            else:
                stats.streak_days = 1  # start or reset streak
            stats.last_resolved_date = today

            stats.save(update_fields=[
                "xp_total", "total_resolved", "level",
                "streak_days", "last_resolved_date", "updated_at",
            ])

            if stats.level > old_level:
                _fire_level_up_notification(self.owner, old_level, stats.level)
        except Exception:
            _log.exception(
                "Failed to update gamification stats for badge %s owner_id=%s",
                self.pk, getattr(self, "owner_id", None),
            )

    def escalate(self, escalate_to_user):
        """Escalate to next level up."""
        from django.utils import timezone
        self.escalated = True
        self.escalated_at = timezone.now()
        self.escalated_to = escalate_to_user
        self.save(update_fields=[
            "escalated", "escalated_at", "escalated_to", "updated_at",
        ])


class AuditScanRecord(ModelMixin):
    """
    Execution history for audit domain scans.
    
    Tracks each on-demand or weekly scan run per domain for the audit
    dashboard — last scan date, progress, issues found, etc.
    """

    DOMAIN_CHOICES = [
        ("tasks_and_time", "Tasks & Time"),
        ("projects", "Projects"),
        ("invoices_and_billing", "Invoices & Billing"),
        ("orders_and_pos", "Orders & POs"),
        ("clients", "Clients"),
        ("vendors", "Vendors"),
    ]

    STATUS_CHOICES = [
        ("pending", "Pending"),
        ("running", "Running"),
        ("completed", "Completed"),
        ("failed", "Failed"),
    ]

    domain = models.CharField(max_length=32, choices=DOMAIN_CHOICES, db_index=True)
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default="pending")
    started_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    total_objects_evaluated = models.PositiveIntegerField(default=0)
    current_progress = models.PositiveIntegerField(default=0)
    badges_created = models.PositiveIntegerField(default=0)
    badges_skipped = models.PositiveIntegerField(default=0)
    celery_task_id = models.CharField(max_length=255, blank=True, default="")
    is_initial = models.BooleanField(default=True)
    error_message = models.TextField(blank=True, default="")

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["domain", "-created_at"]),
            models.Index(fields=["status"]),
        ]

    def __str__(self):
        return f"AuditScan({self.get_domain_display()}) — {self.status}"


# ---------------------------------------------------------------------------
# Action Item Badge — extends Badge for Fireflies meetings & email digestion
# ---------------------------------------------------------------------------


class ActionItemBadge(Badge):
    """
    Extends Badge for meeting and email action-item tracking.

    Shared model for two input sources:
    - Fireflies meeting transcripts (action items extracted by AI)
    - Email digestion (action items extracted from incoming emails)

    Multi-table inheritance — the Badge base handles GenericFK, ownership,
    resolution, escalation, and snooze. This child adds source tracking,
    confidence, task linkage, and meeting/email source FKs.
    """

    SOURCE_CHOICES = [
        ("fireflies", "From meeting transcript"),
        ("email", "From email digestion"),
        ("bravo", "Bravo clarification request"),
        ("manual", "Manually created"),
    ]
    ACTION_STATUS_CHOICES = [
        ("pending", "Pending Review"),
        ("accepted", "Task Created (self)"),
        ("delegated", "Task Created (delegated)"),
        ("rejected", "Not Needed"),
        ("linked", "Linked to Existing Task"),
        ("snoozed", "Snoozed"),
        ("expired", "Auto-dismissed"),
    ]

    source = models.CharField(
        max_length=20,
        choices=SOURCE_CHOICES,
        default="fireflies",
    )
    source_meeting = models.ForeignKey(
        "integration.FirefliesMeeting",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="action_badges",
    )
    source_email = models.ForeignKey(
        "integration.GmailEmail",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="action_badges",
    )

    title = models.CharField(max_length=255, blank=True, default="")
    suggested_assignee = models.CharField(
        max_length=100,
        blank=True,
        default="",
        help_text="Name of the person AI thinks should own this action item",
    )
    is_external = models.BooleanField(
        default=False,
        help_text="True if the assignee is NOT a Scout/HRM user",
    )
    priority = models.CharField(
        max_length=10,
        choices=[("high", "High"), ("medium", "Medium"), ("low", "Low")],
        default="medium",
    )
    confidence = models.FloatField(
        default=0.8,
        help_text="AI confidence score (0.0-1.0) for this action item extraction",
    )
    action_status = models.CharField(
        max_length=20,
        choices=ACTION_STATUS_CHOICES,
        default="pending",
        db_index=True,
    )
    created_task = models.ForeignKey(
        "project.Task",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="source_badge",
    )
    linked_task = models.ForeignKey(
        "project.Task",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="linked_badges",
    )
    delegated_to = models.ForeignKey(
        "user.User",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="delegated_badges",
    )
    expires_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="Auto-dismiss after this datetime (default: created_at + 5 days)",
    )

    # Throttle Iteration 2
    action_type = models.CharField(
        max_length=32,
        choices=ActionTypeChoices.choices,
        blank=True,
        default="",
        help_text="Classified action type from Fireflies / email extraction",
    )
    extracted_estimated_hours = models.DecimalField(
        max_digits=8,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Hours suggested by extraction; carried into Task on accept()",
    )
    extracted_task_type = models.CharField(
        max_length=32,
        blank=True,
        default="",
        help_text="Suggested task_type from extraction (TaskTypeChoices value)",
    )
    extracted_deadline = models.DateField(
        null=True,
        blank=True,
        help_text="Suggested deadline from extraction",
    )
    needs_visual_context = models.BooleanField(
        default=False,
        help_text=(
            "True when extraction references visuals (slides, mockups) "
            "that cannot be resolved from transcript text alone."
        ),
    )

    class Meta:
        indexes = [
            models.Index(fields=["source", "action_status"]),
            models.Index(fields=["source_meeting", "action_status"]),
            models.Index(fields=["confidence"]),
        ]

    @property
    def is_pending(self):
        return self.action_status == "pending" and not self.is_resolved

    @property
    def should_expire(self):
        if self.is_resolved or self.action_status not in ("pending", "snoozed"):
            return False
        from django.utils import timezone
        return self.expires_at and timezone.now() >= self.expires_at

    def accept(self, creator=None):
        from project.models import Task

        task = Task.objects.create(
            **self._build_task_create_kwargs(
                assignee=self.owner,
                creator=creator,
            )
        )
        self.created_task = task
        self.action_status = "accepted"
        self.resolve(method="bravo", note=f"Task #{task.id} created")
        self.save(update_fields=["created_task", "action_status"])
        self._record_learning_feedback(accepted=True)
        return task

    def delegate(self, delegate_to_user):
        from project.models import Task

        task = Task.objects.create(
            **self._build_task_create_kwargs(
                assignee=delegate_to_user,
                creator=None,
            )
        )
        self.created_task = task
        self.delegated_to = delegate_to_user
        self.action_status = "delegated"
        self.resolve(
            method="bravo",
            note=f"Task #{task.id} created, assigned to {delegate_to_user}",
        )
        self.save(update_fields=["created_task", "delegated_to", "action_status"])
        self._record_learning_feedback(accepted=True)
        return task

    def reject(self, reason=""):
        from django.utils import timezone
        self.action_status = "rejected"
        self.resolve(method="bravo", note=reason or "Marked as not needed")
        self.save(update_fields=["action_status"])
        self._record_learning_feedback(accepted=False)

    def link_to_task(self, task):
        from django.utils import timezone
        self.linked_task = task
        self.action_status = "linked"
        self.resolve(method="bravo", note=f"Linked to Task #{task.id}")
        self.save(update_fields=["linked_task", "action_status"])
        self._record_learning_feedback(accepted=True)

    def _map_priority(self):
        mapping = {"high": 1, "medium": 3, "low": 5}
        return mapping.get(self.priority, 3)

    def _build_task_create_kwargs(self, *, assignee, creator=None) -> dict:
        from decimal import Decimal

        from ai_agents.constants import ActionTypeChoices
        from project.constants import TaskComplexityChoices, TaskTypeChoices

        project = None
        if self.source_meeting:
            project = self.source_meeting.project
        elif self.source_email:
            project = self.source_email.project

        kwargs = {
            "project": project,
            "name": self.title or self.description[:255],
            "description": self.description,
            "assignee": assignee,
            "priority": self._map_priority(),
            "is_ai_generated": True,
        }
        if creator is not None:
            kwargs["created_by"] = creator

        is_revision = self.action_type == ActionTypeChoices.REVISION_REQUEST
        if is_revision and self.linked_task_id:
            linked = self.linked_task
            kwargs["parent"] = linked
            kwargs["project"] = linked.project
            kwargs["complexity"] = TaskComplexityChoices.SIMPLE
            kwargs["estimated_hours"] = Decimal("1.0")
            if self.extracted_estimated_hours is not None:
                kwargs["estimated_hours"] = self.extracted_estimated_hours
        else:
            if self.extracted_task_type:
                tt = self.extracted_task_type
                if tt in TaskTypeChoices.values:
                    kwargs["task_type"] = tt
            if self.extracted_estimated_hours is not None:
                kwargs["estimated_hours"] = self.extracted_estimated_hours
            if self.extracted_deadline:
                from datetime import datetime

                from django.utils import timezone as tz

                due = datetime.combine(
                    self.extracted_deadline,
                    datetime.max.time().replace(microsecond=0),
                )
                if tz.is_naive(due):
                    due = tz.make_aware(due)
                kwargs["due_at"] = due

        return kwargs

    def _record_learning_feedback(self, accepted: bool):
        try:
            from integration.services.learning import RoutingLearningService
            RoutingLearningService.record_badge_feedback(self, accepted=accepted)
        except Exception:
            import logging
            logging.getLogger(__name__).exception(
                "Learning feedback failed for badge %s", self.pk
            )

# Throttle Iteration 2
class EstimationBaseline(ModelMixin):
    """
    Calibrated average hours by (task_type, complexity) from TimeTracker history.
    """

    task_type = models.CharField(
        max_length=32,
        choices=TaskTypeChoices.choices,
    )
    complexity = models.CharField(
        max_length=16,
        choices=TaskComplexityChoices.choices,
    )
    average_hours = models.DecimalField(max_digits=8, decimal_places=2)
    median_hours = models.DecimalField(max_digits=8, decimal_places=2)
    sample_count = models.PositiveIntegerField()
    p75_hours = models.DecimalField(
        max_digits=8,
        decimal_places=2,
        null=True,
        blank=True,
    )
    last_calibrated_at = models.DateTimeField()

    class Meta:
        verbose_name = "Estimation Baseline"
        verbose_name_plural = "Estimation Baselines"
        unique_together = [("task_type", "complexity")]
        ordering = ["task_type", "complexity"]

    def __str__(self):
        return (
            f"{self.task_type}/{self.complexity}: "
            f"avg={self.average_hours}h (n={self.sample_count})"
        )


class EstimationSignal(ModelMixin):
    """Throttle A8 — learned multipliers (Phase 3)."""

    class SignalType(models.TextChoices):
        PERSON_VELOCITY = "person_velocity", "Per-Person Velocity"
        CLIENT_MULTIPLIER = "client_multiplier", "Client Complexity"
        REVISION_PROBABILITY = "revision_probability", "Revision Probability"

    signal_type = models.CharField(max_length=32, choices=SignalType.choices)
    task_type = models.CharField(
        max_length=32,
        choices=TaskTypeChoices.choices,
        null=True,
        blank=True,
    )
    complexity = models.CharField(
        max_length=16,
        choices=TaskComplexityChoices.choices,
        null=True,
        blank=True,
    )
    user_id = models.IntegerField(null=True, blank=True)
    client_id = models.IntegerField(null=True, blank=True)
    multiplier = models.DecimalField(max_digits=5, decimal_places=3, default=Decimal("1.000"))
    sample_count = models.PositiveIntegerField(default=0)
    last_computed_at = models.DateTimeField()

    class Meta:
        verbose_name = "Estimation Signal"
        verbose_name_plural = "Estimation Signals"
        unique_together = [
            ("signal_type", "task_type", "complexity", "user_id", "client_id"),
        ]
        ordering = ["signal_type", "task_type", "complexity"]

    def __str__(self):
        return (
            f"{self.signal_type} {self.task_type}/{self.complexity} "
            f"m={self.multiplier} n={self.sample_count}"
        )


class TaskPlanLearningSnapshot(ModelMixin):
    """Throttle A12 — periodic aggregate of TaskPlanFeedback by project_type."""

    project_type = models.CharField(max_length=50, unique=True, db_index=True)
    feedback_count = models.PositiveIntegerField(default=0)
    actions = models.JSONField(default=dict, blank=True)
    sample_reasons = models.JSONField(default=list, blank=True)
    aggregated_at = models.DateTimeField()

    class Meta:
        verbose_name = "Task Plan Learning Snapshot"
        verbose_name_plural = "Task Plan Learning Snapshots"
        ordering = ["project_type"]

    def __str__(self) -> str:
        return f"PlanLearning {self.project_type} n={self.feedback_count}"


class UtilizationAlertState(ModelMixin):
    """
    B11 fire-once state: tracks whether a user is currently above a utilisation threshold.
    """

    user = models.ForeignKey(
        "user.User",
        on_delete=models.CASCADE,
        related_name="utilization_alert_states",
    )
    threshold_key = models.CharField(
        max_length=16,
        help_text="Threshold band key, e.g. '85' or '100'.",
    )
    is_above = models.BooleanField(
        default=False,
        help_text="True while utilisation remains at/above this threshold band.",
    )

    class Meta:
        verbose_name = "Utilization Alert State"
        verbose_name_plural = "Utilization Alert States"
        unique_together = [("user", "threshold_key")]

    def __str__(self):
        return f"{self.user_id} @ {self.threshold_key}: above={self.is_above}"


# ---------------------------------------------------------------------------
# User Badge Gamification Stats (Gap 3)
# ---------------------------------------------------------------------------


class UserBadgeStats(models.Model):
    """
    Persisted gamification counters per user for the badge system.

    Updated in-transaction whenever a badge is resolved by a human (or Bravo).
    Auto-resolved badges (method='auto') are excluded so the leaderboard
    reflects active work, not background system cleanup.
    """

    user = models.OneToOneField(
        "user.User",
        on_delete=models.CASCADE,
        related_name="badge_stats",
    )
    xp_total = models.PositiveIntegerField(
        default=0,
        help_text="Lifetime XP earned from resolving badges",
    )
    total_resolved = models.PositiveIntegerField(
        default=0,
        help_text="Lifetime count of human/bravo-resolved badges",
    )
    level = models.PositiveSmallIntegerField(
        default=1,
        help_text="Current level (1-20). Increases every 10 resolved badges.",
    )
    streak_days = models.PositiveSmallIntegerField(
        default=0,
        help_text="Consecutive days the user has resolved at least one badge",
    )
    last_resolved_date = models.DateField(
        null=True,
        blank=True,
        help_text="Date of the most recent active resolve (used to compute streak)",
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "User Badge Stats"
        verbose_name_plural = "User Badge Stats"

    def __str__(self):
        return f"BadgeStats[user={self.user_id}] level={self.level} xp={self.xp_total}"


def _fire_level_up_notification(user, old_level, new_level):
    """Send a real-time notification when a user reaches a new badge level."""
    try:
        from notification.constants import NotificationTypeChoices
        from notification.models import Notification
        n = Notification.objects.create(
            title=f"Level Up! You reached Level {new_level}",
            message=(
                f"Congratulations! You leveled up from Level {old_level} to "
                f"Level {new_level} by resolving badges. Keep up the great work!"
            ),
            notification_type=NotificationTypeChoices.BADGE_DIGEST,
        )
        n.recipients.add(user)
    except Exception:
        import logging
        logging.getLogger(__name__).exception(
            "Failed to fire level-up notification for user %s", getattr(user, "pk", None)
        )


# =============================================================================
# System Prompt Template (D10)
# =============================================================================


class SystemPromptTemplate(ModelMixin):
    """
    Versioned DB-managed system prompt templates for Bravo agents.

    Exactly one record per (key, is_active=True) is enforced at the DB level.
    Use SystemPromptTemplate.get_active(key) to fetch the live prompt body.
    """

    key = models.CharField(
        max_length=100,
        db_index=True,
        help_text="Stable identifier for this template (e.g. 'supervisor', 'billing')",
    )
    version = models.PositiveSmallIntegerField(
        default=1,
        help_text="Monotonically increasing version number",
    )
    body = models.TextField(
        help_text="Full system prompt body. Supports {today} and {context} placeholders.",
    )
    change_summary = models.CharField(
        max_length=255,
        blank=True,
        help_text="Short description of what changed in this version",
    )
    is_active = models.BooleanField(
        default=False,
        db_index=True,
        help_text="Only one active version per key at a time",
    )

    class Meta:
        ordering = ["-version"]
        indexes = [
            models.Index(fields=["key", "is_active"]),
        ]
        constraints = [
            # DB-level uniqueness: at most one active version per key
            models.UniqueConstraint(
                fields=["key"],
                condition=models.Q(is_active=True),
                name="unique_active_prompt_per_key",
            ),
        ]

    def __str__(self):
        active = " [ACTIVE]" if self.is_active else ""
        return f"SystemPromptTemplate({self.key} v{self.version}{active})"

    def activate(self):
        """Deactivate all other versions of this key and activate self."""
        SystemPromptTemplate.objects.filter(key=self.key, is_active=True).update(is_active=False)
        self.is_active = True
        self.save(update_fields=["is_active", "updated_at"])

    @classmethod
    def get_active(cls, key: str) -> str | None:
        """Return the active prompt body for a key, or None if not found."""
        try:
            return cls.objects.get(key=key, is_active=True).body
        except cls.DoesNotExist:
            return None


# =============================================================================
# Bravo Correction (D12)
# =============================================================================


class BravoCorrectionType(models.TextChoices):
    WRONG_ANSWER = "wrong_answer", "Wrong answer"
    WRONG_ACTION = "wrong_action", "Wrong action taken"
    MISSED_CONTEXT = "missed_context", "Missed context / should have known"


class BravoCorrection(ModelMixin):
    """
    Captures user corrections to Bravo responses for human review and training.

    Submitted via the chat UI when a user clicks 'This was wrong'.
    Andy and Temi review in Django admin to improve prompts/rules.
    """

    session = models.ForeignKey(
        "BusinessSession",
        on_delete=models.CASCADE,
        related_name="corrections",
    )
    message = models.ForeignKey(
        "BusinessMessage",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="corrections",
        help_text="The specific Bravo message being corrected",
    )

    correction_type = models.CharField(
        max_length=20,
        choices=BravoCorrectionType.choices,
        help_text="What kind of mistake did Bravo make?",
    )

    user_expected = models.TextField(
        help_text="What the user expected Bravo to do or say",
    )
    reviewer_note = models.TextField(
        blank=True,
        help_text="Admin/reviewer notes after triage",
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    reviewed_by = models.ForeignKey(
        "user.User",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="bravo_corrections_reviewed",
    )

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["session", "-created_at"]),
            models.Index(fields=["reviewed_at"]),
        ]

    def __str__(self):
        return f"BravoCorrection [{self.correction_type}] on session {self.session_id}"

from ai_agents.reporting.schema.models import SchemaEmbedding  # noqa: F401
