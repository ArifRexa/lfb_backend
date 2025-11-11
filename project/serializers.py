from rest_framework import serializers
from rest_framework.exceptions import ValidationError
from app.utils.serializers import BaseModelSerializer
from library.serializers import AssetSerializer
from project.constants import TaskStatusChoices
from project.models import (
    DecorationMethod,
    DeliveryMethod,
    MerchCategory,
    MerchItem,
    MerchItemDecoration,
    MerchSizeOption,
    Project,
    ProjectAsset,
    ProjectProposal,
    ProjectStatusChoices,
    Task,
    TaskAsset,
    TaskComment,
    TaskRevision,
    WorkType,
)
from user.serializers import MiniUserSerializer, UserBasicInfoSerializer
from user.constants import UserRoleChoices


class ProjectSerializer(BaseModelSerializer):
    count_action_required = serializers.IntegerField(read_only=True)

    class Meta:
        model = Project
        fields = "__all__"
        read_only_fields = [
            "pending_at",
            "owner_approved_at",
            "in_progress_at",
            "review_at",
            "revision_at",
            "approved_at",
            "completed_at",
            "cancelled_at",
            "status",
        ]
        # extra_kwargs = {
        #     "pending_at": {"read_only": True},
        #     "owner_approved_at": {"read_only": True},
        #     "in_progress_at": {"read_only": True},
        #     "review_at": {"read_only": True},
        #     "revision_at": {"read_only": True},
        #     "approved_at": {"read_only": True},
        #     "completed_at": {"read_only": True},
        #     "cancelled_at": {"read_only": True},
        #     "status": {"read_only": True},
        # }


class ProjectMiniSerializer(BaseModelSerializer):
    class Meta:
        model = Project
        fields = ["id", "code", "name", "status"]


class ProjectProposalSerializer(BaseModelSerializer):
    representor_serializers = {"project": ProjectMiniSerializer}

    class Meta:
        model = ProjectProposal
        fields = "__all__"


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

    subtask_count = serializers.IntegerField(read_only=True)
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


class DecorationMethodSerializer(BaseModelSerializer):
    class Meta:
        model = DecorationMethod
        fields = ["id", "name", "description", "best_for"]


class DeliveryMethodSerializer(BaseModelSerializer):
    class Meta:
        model = DeliveryMethod
        fields = ["id", "name", "transit_days", "is_default"]


class MerchSizeOptionSerializer(BaseModelSerializer):
    class Meta:
        model = MerchSizeOption
        fields = ["id", "label", "cut", "youth", "minimum_order_quantity"]


class MerchItemDecorationSerializer(BaseModelSerializer):
    representor_serializers = {"decoration_method": DecorationMethodSerializer}

    class Meta:
        model = MerchItemDecoration
        fields = ["id", "decoration_method", "notes"]


class MerchItemSerializer(BaseModelSerializer):
    sizes = MerchSizeOptionSerializer(many=True, read_only=True)
    decorations = serializers.SerializerMethodField()
    default_delivery_method = DeliveryMethodSerializer(read_only=True)

    class Meta:
        model = MerchItem
        fields = [
            "id",
            "name",
            "sizing_notes",
            "default_delivery_method",
            "sizes",
            "decorations",
        ]

    def get_decorations(self, obj):
        decorations = [
            link.decoration_method for link in obj.decorations.all()
        ]
        return DecorationMethodSerializer(decorations, many=True).data


class MerchCategorySerializer(BaseModelSerializer):
    items = MerchItemSerializer(many=True, read_only=True)

    class Meta:
        model = MerchCategory
        fields = ["id", "name", "description", "items"]


class WorkTypeSerializer(BaseModelSerializer):
    class Meta:
        model = WorkType
        fields = ["id", "name", "category", "description"]


class WorkTypeCatalogSerializer(WorkTypeSerializer):
    categories = MerchCategorySerializer(
        many=True, read_only=True, source="merch_categories"
    )

    class Meta(WorkTypeSerializer.Meta):
        fields = WorkTypeSerializer.Meta.fields + ["categories"]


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


class MerchandiseOrderSerializer(ProjectSerializer):
    pass


class ProjectStatusUpdateSerializer(BaseModelSerializer):
    class Meta:
        model = Project
        fields = ["status"]

    def validate_status(self, value):
        instance: Project | None = self.instance
        if not instance:  # if it's a create operation
            return value

        allowed_statuses_for_role = {
            UserRoleChoices.CLIENT: [
                ProjectStatusChoices.PENDING,
                ProjectStatusChoices.REVISION,
                ProjectStatusChoices.APPROVED,
            ],
            UserRoleChoices.OWNER: [
                ProjectStatusChoices.PENDING,
                ProjectStatusChoices.ON_HOLD,
                ProjectStatusChoices.APPROVED_BY_OWNER,
                ProjectStatusChoices.CANCELLED,
            ],
            UserRoleChoices.PROJECT_MANAGER: [
                ProjectStatusChoices.IN_PROGRESS,
                ProjectStatusChoices.ON_HOLD,
                ProjectStatusChoices.REVIEW,
                ProjectStatusChoices.COMPLETED,
            ],
        }
        status_prerequisites = {
            ProjectStatusChoices.IN_PROGRESS: [
                ProjectStatusChoices.APPROVED_BY_OWNER,
            ],
            ProjectStatusChoices.ON_HOLD: [
                ProjectStatusChoices.APPROVED_BY_OWNER,
            ],
            ProjectStatusChoices.REVIEW: [
                ProjectStatusChoices.APPROVED_BY_OWNER,
                ProjectStatusChoices.IN_PROGRESS,
            ],
            ProjectStatusChoices.REVISION: [
                ProjectStatusChoices.APPROVED_BY_OWNER,
                ProjectStatusChoices.IN_PROGRESS,
                ProjectStatusChoices.REVIEW,
            ],
            ProjectStatusChoices.APPROVED: [
                ProjectStatusChoices.APPROVED_BY_OWNER,
                ProjectStatusChoices.IN_PROGRESS,
                ProjectStatusChoices.REVIEW,
            ],
            ProjectStatusChoices.COMPLETED: [
                ProjectStatusChoices.APPROVED_BY_OWNER,
                ProjectStatusChoices.IN_PROGRESS,
                ProjectStatusChoices.REVIEW,
                ProjectStatusChoices.APPROVED,
            ],
        }

        if value != instance._old_status:
            if role := self.context["request"].user.role:
                if (
                    role in allowed_statuses_for_role
                    and value not in allowed_statuses_for_role[role]
                ):
                    raise serializers.ValidationError(
                        "You dont have the permission to set this status."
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


class ProjectAssetSerializer(BaseModelSerializer):
    class Meta:
        model = ProjectAsset
        fields = "__all__"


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
