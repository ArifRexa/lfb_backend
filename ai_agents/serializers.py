"""
AI Agents Serializers

Serializers for chat sessions and messages.
"""
from rest_framework import serializers
from app.utils.serializers import BaseModelSerializer
from ai_agents.models import (
    ActionItemBadge,
    Badge,
    BadgeType,
    BadgeResolutionMethod,
    ChatSession,
    ChatMessage,
    ChatSessionEvent,
    BusinessSession,
    BusinessMessage,
    BusinessOperation,
    WorkflowDraft,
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
# Badge parent-object enrichment
# ---------------------------------------------------------------------------

def _user_mini(user):
    if user is None:
        return None
    return {"id": user.pk, "name": getattr(user, "name", None), "email": getattr(user, "email", None)}


def _enrich_parent_object(app_label: str, model: str, obj) -> dict:
    """Return a compact, type-specific dict of the most useful fields for
    the badge parent object. Keeps the API response self-contained so the
    frontend doesn't need a second fetch just to render the badge card.

    Each entry is best-effort — missing FK/field is caught and skipped so
    a serialization error in one field never breaks the whole response.
    """
    try:
        if app_label == "project" and model == "project":
            client = getattr(obj, "client", None)
            return {
                "name": obj.name,
                "code": obj.code,
                "status": obj.status,
                "client": _user_mini(client),
                "start_date": str(obj.start_date) if getattr(obj, "start_date", None) else None,
                "desired_due_date": str(obj.desired_due_date) if getattr(obj, "desired_due_date", None) else None,
                "est_end_date": str(obj.est_end_date) if getattr(obj, "est_end_date", None) else None,
            }

        if app_label == "project" and model == "task":
            project = getattr(obj, "project", None)
            assignee = getattr(obj, "assignee", None)
            return {
                "name": obj.name,
                "status": obj.status,
                "priority": getattr(obj, "priority", None),
                "due_at": obj.due_at.isoformat() if getattr(obj, "due_at", None) else None,
                "assignee": _user_mini(assignee),
                "project": {"id": project.pk, "code": project.code, "name": project.name} if project else None,
            }

        if app_label == "client" and model == "order":
            client = getattr(obj, "client", None)
            project = getattr(obj, "project", None)
            status_display = None
            if hasattr(obj, "get_status_display"):
                status_display = obj.get_status_display()
            return {
                "code": getattr(obj, "code", None),
                "status": obj.status,
                "status_display": status_display,
                "client": _user_mini(client),
                "project": {"id": project.pk, "code": project.code, "name": project.name} if project else None,
            }

        if app_label == "purchase_order" and model == "order":
            vendor = getattr(obj, "vendor", None)
            return {
                "status": obj.status,
                "due_date": str(obj.due_date) if getattr(obj, "due_date", None) else None,
                "vendor": {"id": vendor.pk, "name": vendor.name} if vendor else None,
            }

        if app_label == "billing" and model == "bill":
            client = getattr(obj, "client", None)
            return {
                "status": obj.status,
                "due_date": str(obj.due_date) if getattr(obj, "due_date", None) else None,
                "total_amount": str(obj.total_amount) if getattr(obj, "total_amount", None) is not None else None,
                "client": _user_mini(client),
            }

        if app_label == "quoting" and model == "quote":
            client = getattr(obj, "client", None)
            project = getattr(obj, "project", None)
            return {
                "code": getattr(obj, "code", None),
                "status": obj.status,
                "client": _user_mini(client),
                "project": {"id": project.pk, "code": project.code, "name": project.name} if project else None,
            }

        if app_label == "client" and model == "shipment":
            client = getattr(obj, "client", None)
            return {
                "tracking_number": getattr(obj, "tracking_number", None),
                "status": obj.status,
                "client": _user_mini(client),
            }

        if app_label == "inventory" and model == "product":
            return {
                "name": obj.name,
                "sku": getattr(obj, "sku", None),
                "quantity": getattr(obj, "quantity", None),
                "alert_on_quantity": getattr(obj, "alert_on_quantity", None),
            }

        if app_label == "purchase_order" and model == "vendor":
            return {
                "name": obj.name,
                "email": getattr(obj, "email", None),
            }

        if app_label == "client" and model == "clientprofile":
            user = getattr(obj, "user", None)
            return {
                "company_name": getattr(obj, "company_name", None),
                "client": _user_mini(user),
            }

        if app_label == "project" and model == "projectproposal":
            client = getattr(obj, "client", None)
            project = getattr(obj, "project", None)
            return {
                "title": getattr(obj, "title", None),
                "status": obj.status,
                "client": _user_mini(client),
                "project": {"id": project.pk, "code": project.code, "name": project.name} if project else None,
                "sent_at": obj.sent_at.isoformat() if getattr(obj, "sent_at", None) else None,
            }

        if app_label == "project" and model == "opportunity":
            client = getattr(obj, "client", None)
            return {
                "title": getattr(obj, "title", None),
                "status": obj.status,
                "client": _user_mini(client),
                "assigned_pm": _user_mini(obj.assigned_pm),
                "created_at": obj.created_at.isoformat() if getattr(obj, "created_at", None) else None,
            }

        if app_label == "social" and model == "contentitem":
            client = getattr(obj, "client", None)
            return {
                "title": getattr(obj, "title", None),
                "status": obj.status,
                "scheduled_at": obj.scheduled_at.isoformat() if getattr(obj, "scheduled_at", None) else None,
                "client": _user_mini(client),
            }

        if app_label == "social" and model == "conceptbatch":
            client = getattr(obj, "client", None)
            return {
                "status": obj.status,
                "week_of": str(getattr(obj, "week_of", None)) if getattr(obj, "week_of", None) else None,
                "sent_at": obj.sent_at.isoformat() if getattr(obj, "sent_at", None) else None,
                "client": _user_mini(client),
            }

        if app_label == "social" and model == "shoot":
            client = getattr(obj, "client", None)
            return {
                "date": str(obj.date) if getattr(obj, "date", None) else None,
                "status": obj.status,
                "location": getattr(obj, "location", None),
                "client": _user_mini(client),
            }

    except Exception:
        pass  # never let enrichment errors break badge serialization

    return {}


# ---------------------------------------------------------------------------
# Badge serializers
# ---------------------------------------------------------------------------


def compute_viewer_relationship(badge, user):
    """Inbox relationship for the current viewer (approved precedence)."""
    if not user or not getattr(user, "is_authenticated", False) or not user.is_authenticated:
        return None, None
    if badge.escalated_to_id == user.id:
        return "escalated_to", "Escalated to you"
    if badge.owner_id != user.id and badge.routed_to.filter(pk=user.pk).exists():
        return "routed_to", "Routed to you"
    return "owner", None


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
    is_snoozed = serializers.SerializerMethodField()
    badge_type_display = serializers.SerializerMethodField()
    escalated_to = serializers.SerializerMethodField()
    escalated_at = serializers.DateTimeField(read_only=True)
    viewer_relationship = serializers.SerializerMethodField()
    viewer_relationship_label = serializers.SerializerMethodField()

    class Meta:
        model = Badge
        fields = [
            "id",
            "badge_type",
            "badge_type_display",
            "description",
            "rule_key",
            "owner",
            "routed_to",
            "resolved_at",
            "resolution_method",
            "escalated",
            "escalated_to",
            "escalated_at",
            "viewer_relationship",
            "viewer_relationship_label",
            "content_type",
            "object_id",
            "parent_object_display",
            "suggested_action",
            "suggested_tool",
            "resolution_options",
            "recommended_agent",
            "remediation_hint",
            "snoozed_until",
            "snooze_count",
            "is_snoozed",
            "created_at",
        ]
        read_only_fields = fields

    def get_escalated_to(self, obj):
        if not obj.escalated_to_id:
            return None
        return UserBasicInfoSerializer(obj.escalated_to).data

    def get_viewer_relationship(self, obj) -> str | None:
        request = self.context.get("request")
        if not request:
            return None
        rel, _ = compute_viewer_relationship(obj, request.user)
        return rel

    def get_viewer_relationship_label(self, obj) -> str | None:
        request = self.context.get("request")
        if not request:
            return None
        _, label = compute_viewer_relationship(obj, request.user)
        return label

    def get_badge_type_display(self, obj) -> str:
        return obj.get_badge_type_display() if hasattr(obj, "get_badge_type_display") else obj.badge_type.capitalize()

    def get_is_snoozed(self, obj) -> bool:
        if not obj.snoozed_until:
            return False
        from django.utils import timezone
        return obj.snoozed_until > timezone.now()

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
        parent = obj.parent_object
        base = {
            "type": ct.model,
            "app": ct.app_label,
            "id": obj.object_id,
            "str": str(parent) if parent else None,
        }
        if parent is None:
            return base
        base["detail"] = _enrich_parent_object(ct.app_label, ct.model, parent)
        return base

    def get_resolution_options(self, obj) -> list:
        """Multiple-choice options the user can pick to close the badge.

        Computed from the rule registry at read time — no DB column. Empty
        list for resolved badges and for legacy/manual badges whose rule has
        no options configured.

        Audit overrides:
        - Day 20 Bose decision: when resolution_data.needs_bose_decision is
          True, expose day20_fix_myself / day20_forward / day20_escalate_andy
          instead of the rule's normal options.
        - Pattern stagnation: audit_pattern_stagnation rule uses pattern-specific
          options since the rule is created dynamically without options in the
          static registry.
        """
        if obj.is_resolved:
            return []

        from ai_agents.services.badge_rules import get_options_for_rule

        options = get_options_for_rule(obj.rule_key, badge=obj)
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


class BadgeBatchResolveSerializer(serializers.Serializer):
    badge_ids = serializers.ListField(
        child=serializers.IntegerField(min_value=1),
        allow_empty=False,
    )
    vertical = serializers.CharField()


class BadgeEscalateSerializer(serializers.Serializer):
    escalate_to = serializers.IntegerField(
        help_text="User ID who should receive the escalation",
    )
    reason = serializers.CharField(
        required=False, default="", allow_blank=True,
        help_text="Optional note appended to resolution_note as [escalation reason]",
    )


class BadgeSnoozeSerializer(serializers.Serializer):
    duration = serializers.ChoiceField(
        choices=["4h", "24h", "3d", "custom"],
        default="24h",
        help_text="Snooze preset: 4h, 24h, 3d, or custom",
    )
    snooze_until = serializers.DateTimeField(
        required=False,
        help_text="Required when duration=custom; must be in the future",
    )

    def validate(self, attrs):
        from django.utils import timezone

        if attrs.get("duration") == "custom":
            until = attrs.get("snooze_until")
            if until is None:
                raise serializers.ValidationError(
                    {"snooze_until": "Required when duration is custom."}
                )
            if until <= timezone.now():
                raise serializers.ValidationError(
                    {"snooze_until": "Must be in the future."}
                )
        return attrs


class AuditBadgeSerializer(serializers.Serializer):
    """Read-only serializer for audit dashboard badge list items."""

    def to_representation(self, instance):
        badge = instance
        return {
            "id": badge.id,
            "badge_type": badge.badge_type,
            "rule_key": badge.rule_key,
            "description": badge.description,
            "owner_id": badge.owner_id,
            "owner_name": badge.owner.name if badge.owner else None,
            "routed_to": [
                {"id": u.id, "name": u.name, "email": u.email}
                for u in badge.routed_to.all()
            ],
            "resolved": badge.is_resolved,
            "resolved_at": str(badge.resolved_at) if badge.resolved_at else None,
            "escalated": badge.escalated,
            "escalated_to": badge.escalated_to.name if badge.escalated_to else None,
            "resolution_data": badge.resolution_data or {},
            "hours_open": round(badge.hours_open, 1),
            "created_at": str(badge.created_at),
            "content_type": badge.content_type.model,
            "object_id": badge.object_id,
        }


# ---------------------------------------------------------------------------
# Action Item Badge serializers
# ---------------------------------------------------------------------------


class ActionItemBadgeListSerializer(BadgeListSerializer):
    representor_serializers = {
        **BadgeListSerializer.representor_serializers,
        "delegated_to": UserBasicInfoSerializer,
    }

    class Meta(BadgeListSerializer.Meta):
        model = ActionItemBadge
        fields = BadgeListSerializer.Meta.fields + [
            "source",
            "source_meeting",
            "source_email",
            "title",
            "suggested_assignee",
            "is_external",
            "priority",
            "confidence",
            "action_status",
            "created_task",
            "linked_task",
            "delegated_to",
            "expires_at",
            "action_type",
            "extracted_estimated_hours",
            "extracted_task_type",
            "extracted_deadline",
            "needs_visual_context",
        ]
        read_only_fields = fields


class ActionItemBadgeDetailSerializer(ActionItemBadgeListSerializer):
    class Meta(ActionItemBadgeListSerializer.Meta):
        fields = ActionItemBadgeListSerializer.Meta.fields + [
            "resolution_note",
            "escalated_at",
            "escalated_to",
        ]
        read_only_fields = fields


class ActionItemBadgeAcceptSerializer(serializers.Serializer):
    pass


class ActionItemBadgeDelegateSerializer(serializers.Serializer):
    delegate_to = serializers.IntegerField(
        help_text="User ID to delegate this action item to",
    )


class ActionItemBadgeRejectSerializer(serializers.Serializer):
    reason = serializers.CharField(
        required=False, default="", allow_blank=True,
        help_text="Optional reason for rejecting (used for AI learning)",
    )


class ActionItemBadgeLinkSerializer(serializers.Serializer):
    task_id = serializers.IntegerField(
        help_text="ID of the existing task to link to",
    )


class IntakeResolveSerializer(serializers.Serializer):
    action = serializers.ChoiceField(
        choices=["select_client", "pass", "disregard"],
    )
    project_id = serializers.IntegerField(required=False)
    user_ids = serializers.ListField(
        child=serializers.IntegerField(),
        required=False,
        default=[],
        help_text="User IDs to pass the intake to (for 'pass' action)",
    )


class WorkflowDraftListSerializer(BaseModelSerializer):
    class Meta:
        model = WorkflowDraft
        fields = [
            "id",
            "workflow_type",
            "current_step",
            "status",
            "pm_approved_at",
            "owner_committed_at",
            "expires_at",
            "updated_at",
            "created_at",
        ]
        read_only_fields = fields


class WorkflowDraftDetailSerializer(BaseModelSerializer):
    pm_approved_by = serializers.SerializerMethodField()
    owner_committed_by = serializers.SerializerMethodField()
    project = serializers.SerializerMethodField()
    task_totals = serializers.SerializerMethodField()

    class Meta:
        model = WorkflowDraft
        fields = [
            "id",
            "session",
            "workflow_type",
            "current_step",
            "status",
            "draft_payload",
            "collected_entities",
            "pm_approved_by",
            "pm_approved_at",
            "owner_committed_by",
            "owner_committed_at",
            "project",
            "task_totals",
            "expires_at",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields

    def get_pm_approved_by(self, obj):
        user = obj.pm_approved_by
        if not user:
            return None
        return {"id": user.id, "name": getattr(user, "name", None)}

    def get_owner_committed_by(self, obj):
        user = obj.owner_committed_by
        if not user:
            return None
        return {"id": user.id, "name": getattr(user, "name", None)}

    def get_project(self, obj):
        return (obj.draft_payload or {}).get("project") or {}

    def get_task_totals(self, obj):
        tasks = (obj.draft_payload or {}).get("tasks") or []
        return {
            "total": len(tasks),
            "pending": sum(1 for t in tasks if t.get("status") == "pending"),
            "committed": sum(1 for t in tasks if t.get("status") == "committed"),
            "skipped": sum(1 for t in tasks if t.get("status") == "skipped"),
        }


class WorkflowDraftCommitSerializer(serializers.Serializer):
    edited_tasks = serializers.ListField(
        child=serializers.DictField(),
        required=False,
        default=list,
        help_text=(
            "Optional per-task overrides before bulk commit, e.g. "
            "[{draft_id, estimated_hours, assignee_id}]"
        ),
    )
