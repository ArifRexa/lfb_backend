"""
AI Agents Admin

Admin interface for viewing and managing chat sessions.
"""

from django.contrib import admin
from ai_agents.models import (
    ActionItemBadge,
    AuditScanRecord,
    Badge,
    BravoCorrection,
    ChatSession,
    ChatMessage,
    ChatSessionEvent,
    BusinessSession,
    BusinessMessage,
    BusinessOperation,
    EstimationBaseline,
    EstimationSignal,
    WorkflowDraft,
    BravoAuditEvent,
    SystemPromptTemplate,
    UserContext,
)


@admin.register(ChatSession)
class ChatSessionAdmin(admin.ModelAdmin):
    list_display = [
        "session_id",
        "user",
        "agent_type",
        "status",
        "message_count",
        "project_created",
        "project",
        "started_at",
        "last_activity_at",
    ]
    list_filter = ["status", "agent_type", "project_created", "conversation_complete", "created_at"]
    search_fields = ["session_id", "user__username", "user__email"]
    readonly_fields = ["session_id", "started_at", "last_activity_at", "created_at", "updated_at"]
    raw_id_fields = ["user", "project"]

    fieldsets = (
        ("Session Info", {
            "fields": ("session_id", "user", "agent_type", "status")
        }),
        ("Progress", {
            "fields": ("conversation_complete", "project_created", "project", "message_count")
        }),
        ("Timestamps", {
            "fields": ("started_at", "completed_at", "last_activity_at", "created_at", "updated_at")
        }),
        ("Metadata", {
            "fields": ("metadata",),
            "classes": ("collapse",)
        }),
    )


@admin.register(ChatMessage)
class ChatMessageAdmin(admin.ModelAdmin):
    list_display = [
        "id",
        "session",
        "role",
        "sequence_number",
        "message_type",
        "content_preview",
        "timestamp",
    ]
    list_filter = ["role", "message_type", "created_at"]
    search_fields = ["session__session_id", "content"]
    readonly_fields = ["timestamp", "created_at", "updated_at"]
    raw_id_fields = ["session"]

    def content_preview(self, obj):
        return obj.content[:100] + "..." if len(obj.content) > 100 else obj.content
    content_preview.short_description = "Content"

    fieldsets = (
        ("Message Info", {
            "fields": ("session", "role", "sequence_number", "message_type")
        }),
        ("Content", {
            "fields": ("content",)
        }),
        ("Tool Data", {
            "fields": ("tool_calls", "tool_call_id"),
            "classes": ("collapse",)
        }),
        ("Metadata", {
            "fields": ("metadata", "timestamp", "created_at", "updated_at"),
            "classes": ("collapse",)
        }),
    )


@admin.register(ChatSessionEvent)
class ChatSessionEventAdmin(admin.ModelAdmin):
    list_display = [
        "id",
        "session",
        "event_type",
        "description",
        "timestamp",
    ]
    list_filter = ["event_type", "timestamp"]
    search_fields = ["session__session_id", "description"]
    readonly_fields = ["timestamp", "created_at", "updated_at"]
    raw_id_fields = ["session"]

    fieldsets = (
        ("Event Info", {
            "fields": ("session", "event_type", "description")
        }),
        ("Event Data", {
            "fields": ("event_data",)
        }),
        ("Timestamps", {
            "fields": ("timestamp", "created_at", "updated_at"),
            "classes": ("collapse",)
        }),
    )


# =============================================================================
# Business Assistant Admin
# =============================================================================


@admin.register(BusinessSession)
class BusinessSessionAdmin(admin.ModelAdmin):
    list_display = [
        "session_id_short",
        "user",
        "status",
        "current_agent",
        "message_count",
        "started_at",
        "last_activity_at",
    ]
    list_filter = ["status", "current_agent", "created_at"]
    search_fields = ["session_id", "user__username", "user__email"]
    readonly_fields = ["session_id", "started_at", "last_activity_at", "created_at", "updated_at"]
    raw_id_fields = ["user"]

    def session_id_short(self, obj):
        return obj.session_id[:12] + "..."
    session_id_short.short_description = "Session ID"


@admin.register(BusinessMessage)
class BusinessMessageAdmin(admin.ModelAdmin):
    list_display = [
        "id",
        "session_short",
        "role",
        "agent_name",
        "sequence_number",
        "content_preview",
        "timestamp",
    ]
    list_filter = ["role", "agent_name", "created_at"]
    search_fields = ["session__session_id", "content"]
    readonly_fields = ["timestamp", "created_at", "updated_at"]
    raw_id_fields = ["session"]

    def session_short(self, obj):
        return obj.session.session_id[:8] + "..."
    session_short.short_description = "Session"

    def content_preview(self, obj):
        return obj.content[:80] + "..." if len(obj.content) > 80 else obj.content
    content_preview.short_description = "Content"


@admin.register(BusinessOperation)
class BusinessOperationAdmin(admin.ModelAdmin):
    list_display = [
        "id",
        "session_short",
        "operation_type",
        "agent_name",
        "tool_name",
        "success",
        "approval_status",
        "started_at",
    ]
    list_filter = ["operation_type", "success", "approval_status", "agent_name"]
    search_fields = ["session__session_id", "tool_name", "agent_name"]
    readonly_fields = ["started_at", "completed_at", "created_at", "updated_at"]
    raw_id_fields = ["session", "approved_by"]

    def session_short(self, obj):
        return obj.session.session_id[:8] + "..."
    session_short.short_description = "Session"


# =============================================================================
# Bravo Workflow Engine Admin
# =============================================================================


@admin.register(WorkflowDraft)
class WorkflowDraftAdmin(admin.ModelAdmin):
    list_display = [
        "id",
        "session_short",
        "workflow_type",
        "current_step",
        "status",
        "pm_approved_at",
        "owner_committed_at",
        "expires_at",
        "updated_at",
    ]
    list_filter = ["status", "workflow_type", "created_at"]
    search_fields = ["session__session_id", "workflow_type"]
    readonly_fields = [
        "created_at",
        "updated_at",
        "pm_approved_at",
        "owner_committed_at",
    ]
    raw_id_fields = ["session", "pm_approved_by", "owner_committed_by"]

    def session_short(self, obj):
        return obj.session.session_id[:8] + "..."
    session_short.short_description = "Session"


@admin.register(BravoAuditEvent)
class BravoAuditEventAdmin(admin.ModelAdmin):
    list_display = [
        "id",
        "session_short",
        "event_type",
        "workflow_type",
        "llm_calls_count",
        "estimated_cost_usd",
        "created_at",
    ]
    list_filter = ["event_type", "workflow_type", "created_at"]
    search_fields = ["session__session_id", "workflow_type", "input_request"]
    readonly_fields = ["created_at", "updated_at"]
    raw_id_fields = ["session"]

    def session_short(self, obj):
        return obj.session.session_id[:8] + "..."
    session_short.short_description = "Session"


@admin.register(UserContext)
class UserContextAdmin(admin.ModelAdmin):
    list_display = ["id", "user", "updated_at"]
    search_fields = ["user__username", "user__email"]
    raw_id_fields = ["user"]


# =============================================================================
# Badge System Admin
# =============================================================================


@admin.register(Badge)
class BadgeAdmin(admin.ModelAdmin):
    list_display = [
        "id",
        "badge_type",
        "description_short",
        "rule_key",
        "owner",
        "content_type",
        "object_id",
        "resolved_at",
        "escalated",
        "created_at",
    ]
    list_filter = ["badge_type", "resolved_at", "escalated", "rule_key", "created_at"]
    search_fields = ["description", "rule_key", "owner__name", "owner__email"]
    readonly_fields = ["created_at", "updated_at"]
    raw_id_fields = ["owner", "escalated_to"]

    def description_short(self, obj):
        return obj.description[:60] + "..." if len(obj.description) > 60 else obj.description
    description_short.short_description = "Description"


@admin.register(ActionItemBadge)
class ActionItemBadgeAdmin(admin.ModelAdmin):
    list_display = [
        "id",
        "title",
        "source",
        "action_type",
        "action_status",
        "owner",
        "suggested_assignee",
        "priority",
        "confidence",
        "source_meeting",
        "created_task",
        "resolved_at",
        "created_at",
    ]
    list_filter = [
        "source",
        "action_type",
        "action_status",
        "priority",
        "resolved_at",
        "created_at",
    ]
    search_fields = ["title", "description", "suggested_assignee", "owner__name"]
    readonly_fields = ["created_at", "updated_at"]
    raw_id_fields = [
        "owner", "source_meeting", "source_email",
        "created_task", "linked_task", "delegated_to",
        "escalated_to",
    ]


@admin.register(EstimationBaseline)
class EstimationBaselineAdmin(admin.ModelAdmin):
    list_display = [
        "id",
        "task_type",
        "complexity",
        "average_hours",
        "median_hours",
        "p75_hours",
        "sample_count",
        "last_calibrated_at",
    ]
    list_filter = ["task_type", "complexity"]
    readonly_fields = ["created_at", "updated_at"]
    ordering = ["task_type", "complexity"]


@admin.register(EstimationSignal)
class EstimationSignalAdmin(admin.ModelAdmin):
    list_display = [
        "id",
        "signal_type",
        "task_type",
        "complexity",
        "user_id",
        "client_id",
        "multiplier",
        "sample_count",
        "last_computed_at",
    ]
    list_filter = ["signal_type", "task_type"]
    ordering = ["signal_type", "task_type", "complexity"]


@admin.register(SystemPromptTemplate)
class SystemPromptTemplateAdmin(admin.ModelAdmin):
    list_display = ["key", "version", "is_active", "change_summary", "created_at"]
    list_filter = ["key", "is_active"]
    search_fields = ["key", "change_summary", "body"]
    readonly_fields = ["created_at", "updated_at"]
    actions = ["activate_selected"]

    def activate_selected(self, request, queryset):
        for template in queryset:
            template.activate()
        self.message_user(request, f"Activated {queryset.count()} template(s).")
    activate_selected.short_description = "Activate selected templates"


@admin.register(BravoCorrection)
class BravoCorrectionAdmin(admin.ModelAdmin):
    list_display = [
        "id",
        "correction_type",
        "session",
        "created_by",
        "reviewed_at",
        "reviewed_by",
        "created_at",
    ]
    list_filter = ["correction_type", "reviewed_at", "created_at"]
    search_fields = ["user_expected", "reviewer_note", "session__session_id"]
    readonly_fields = ["created_at", "updated_at", "session", "message"]
    raw_id_fields = ["reviewed_by"]

    def save_model(self, request, obj, form, change):
        if "reviewed_at" in form.changed_data and not obj.reviewed_at:
            from django.utils import timezone
            obj.reviewed_at = timezone.now()
            obj.reviewed_by = request.user
        super().save_model(request, obj, form, change)


@admin.register(AuditScanRecord)
class AuditScanRecordAdmin(admin.ModelAdmin):
    list_display = ["id", "domain", "status", "badges_created", "badges_skipped", "started_at", "completed_at"]
    list_filter = ["domain", "status", "is_initial"]
    search_fields = ["celery_task_id"]
    readonly_fields = ["created_at", "updated_at"]