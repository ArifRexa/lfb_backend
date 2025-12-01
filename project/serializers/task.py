from rest_framework import serializers
from app.utils.serializers import BaseModelSerializer
from library.serializers import AssetSerializer
from project.constants import TaskStatusChoices
from project.models import (
    Task,
    TaskAsset,
    TaskComment,
    TaskRevision,
)
from project.serializers.project import ProjectMiniSerializer

from user.serializers import UserBasicInfoSerializer
from user.constants import UserRoleChoices


class TaskRevisionSerializer(BaseModelSerializer):
    class Meta:
        model = TaskRevision
        exclude = [
            "project",
        ]
        read_only_fields = [
            "awaiting_approval_at",
            "pending_at",
            "in_progress_at",
            "blocked_at",
            "paused_at",
            "submitted_at",
            "review_at",
            "revisions_required_at",
            "completed_at",
            "cancelled_at",
            "archived_at",
            "ai_suggestion_status",
            "ai_suggested_name",
            "ai_suggested_description",
            "ai_suggested_priority",
            "ai_suggestion_created_at",
            "ai_suggestion_reason",
        ]


class TaskSerializer(BaseModelSerializer):
    representor_serializers = {
        "assignee": UserBasicInfoSerializer,
        "assigned_by": UserBasicInfoSerializer,
        "project": ProjectMiniSerializer,
        "revisions": TaskRevisionSerializer,
    }

    count_subtasks = serializers.IntegerField(read_only=True)
    count_completed_subtasks = serializers.IntegerField(read_only=True)
    count_action_required = serializers.IntegerField(read_only=True)
    count_revisions = serializers.IntegerField(read_only=True)

    class Meta:
        model = Task
        fields = "__all__"
        read_only_fields = [
            "awaiting_approval_at",
            "pending_at",
            "in_progress_at",
            "blocked_at",
            "paused_at",
            "submitted_at",
            "review_at",
            "revisions_required_at",
            "completed_at",
            "cancelled_at",
            "archived_at",
            "ai_suggestion_status",
            "ai_suggested_name",
            "ai_suggested_description",
            "ai_suggested_priority",
            "ai_suggestion_created_at",
            "ai_suggestion_reason",
        ]

    def validate_status(self, value):
        """
        setting the task status during update is not allowed via this serializer
        """
        if self.instance is not None:
            raise serializers.ValidationError(
                "Use the `update api` to update task status."
            )
        parent_validator = getattr(super(), "validate_status", None)
        return parent_validator(value) if parent_validator else value

    def to_representation(self, instance):
        data = super().to_representation(instance)

        # Get current user from context
        request = self.context.get("request")
        user = request.user if request else None

        # Check if user is a Project Manager
        is_project_manager = (
            user
            and hasattr(user, "role")
            and user.role == UserRoleChoices.PROJECT_MANAGER
        )

        # Only show AI suggestions to Project Managers with pending suggestions
        if (
            is_project_manager
            and instance.ai_suggestion_status == Task.AISuggestionStatus.PENDING
        ):
            # Create a nested suggestion object for better UI handling
            data["ai_suggestion"] = {
                "status": instance.ai_suggestion_status,
                "suggested_name": instance.ai_suggested_name or None,
                "suggested_description": instance.ai_suggested_description or None,
                "suggested_priority": instance.ai_suggested_priority,
                "created_at": instance.ai_suggestion_created_at,
                "reason": instance.ai_suggestion_reason or None,
                "current_values": {
                    "name": instance.name,
                    "description": instance.description,
                    "priority": instance.priority,
                },
            }

        # Always remove flat AI suggestion fields from response
        data.pop("ai_suggestion_status", None)
        data.pop("ai_suggested_name", None)
        data.pop("ai_suggested_description", None)
        data.pop("ai_suggested_priority", None)
        data.pop("ai_suggestion_created_at", None)
        data.pop("ai_suggestion_reason", None)

        return data


class TaskAssignmentSerializer(BaseModelSerializer):
    """serializer to assign the task to"""

    assigned_by = serializers.HiddenField(default=serializers.CurrentUserDefault())

    class Meta:
        model = Task
        fields = ["id", "assignee", "assigned_by"]


class TaskAssetSerializer(BaseModelSerializer):
    representor_serializers = {"asset": AssetSerializer}

    class Meta:
        model = TaskAsset
        fields = ["id", "asset", "task", "entry_type"]


class TaskUpdateStatusSerializer(BaseModelSerializer):
    class Meta:
        model = Task
        fields = ["id", "status"]

    def validate_status(self, value):
        instance: Task | None = self.instance
        if not instance:
            return value
        if instance.parent_version or instance.parent:
            return value
        allowed_statuses_for_role = {
            UserRoleChoices.DESIGN_LEAD: [
                TaskStatusChoices.PENDING,
                TaskStatusChoices.PAUSED,
                TaskStatusChoices.IN_PROGRESS,
                TaskStatusChoices.SUBMITTED,
            ],
            UserRoleChoices.PRODUCTION_LEAD: [
                TaskStatusChoices.PENDING,
                TaskStatusChoices.PAUSED,
                TaskStatusChoices.IN_PROGRESS,
                TaskStatusChoices.SUBMITTED,
            ],
            UserRoleChoices.PROJECT_MANAGER: [
                TaskStatusChoices.AWAITING_APPROVAL,
                TaskStatusChoices.PENDING,
                TaskStatusChoices.PAUSED,
                TaskStatusChoices.IN_PROGRESS,
                TaskStatusChoices.SUBMITTED,
                TaskStatusChoices.REVIEW,
                TaskStatusChoices.REVISIONS_REQUIRED,
                TaskStatusChoices.COMPLETED,
                TaskStatusChoices.CANCELLED,
                TaskStatusChoices.BLOCKED,
                TaskStatusChoices.ARCHIVED,
            ],
            UserRoleChoices.CLIENT: [
                TaskStatusChoices.COMPLETED,
                TaskStatusChoices.REVISIONS_REQUIRED,
            ],
            UserRoleChoices.JR_DESIGNER: [],
            UserRoleChoices.JR_PRODUCTION: [],
        }
        status_prerequisites = {
            TaskStatusChoices.COMPLETED: [TaskStatusChoices.SUBMITTED],
        }

        user = self.context["request"].user
        if user and user.role and not instance.parent_id:
            if value not in allowed_statuses_for_role.get(user.role, []):
                raise serializers.ValidationError(
                    "Sorry, you are not authorized to set this status."
                )
        if value in status_prerequisites and not all(
            [
                getattr(instance, f"{status}_at")
                for status in status_prerequisites[value]
            ]
        ):
            raise serializers.ValidationError(
                f"Sorry, you cannot set this status until all {', '.join(status_prerequisites[value])} statuses have been completed."
            )

        return value


class AcceptAISuggestionSerializer(serializers.Serializer):
    """Serializer for accepting AI suggestions with optional PM edits"""

    name = serializers.CharField(
        max_length=255,
        required=False,
        allow_blank=True,
        help_text="Optional: Edit the task name before accepting",
    )
    description = serializers.CharField(
        required=False,
        allow_blank=True,
        help_text="Optional: Edit the task description before accepting",
    )
    priority = serializers.IntegerField(
        required=False,
        min_value=1,
        max_value=5,
        help_text="Optional: Edit the task priority before accepting (1=highest, 5=lowest)",
    )


class TaskCommentSerializer(BaseModelSerializer):
    representor_serializers = {"created_by": UserBasicInfoSerializer}

    class Meta:
        model = TaskComment
        fields = "__all__"
        ignore_always_exclude_fields = ["created_at", "created_by"]


class TaskRevisionDescriptionSerializer(serializers.Serializer):
    """Serializer for AI-generated task revision description response"""

    success = serializers.BooleanField(read_only=True)
    description = serializers.CharField(read_only=True, allow_null=True)
    error = serializers.CharField(read_only=True, required=False)
    task_revision_id = serializers.IntegerField(read_only=True, required=False)
    task_name = serializers.CharField(read_only=True, required=False)
    project_name = serializers.CharField(read_only=True, required=False)
