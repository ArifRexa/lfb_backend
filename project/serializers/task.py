from django.core.exceptions import ValidationError
from rest_framework import serializers
from app.utils.serializers import BaseModelSerializer, ContentTypeByNameSerializer
from library.serializers import AssetSerializer
from project.constants import TaskStatusChoices
from project.models import (
    Task,
    TaskAsset,
    TaskComment,
    TaskRevision,
)
from project.models.task import TaskStatusTracking, TaskTaggedObject, TimeTracker
from project.permissions import has_task_status_change_permission
from project.serializers.project import ProjectMiniSerializer

from project.serializers.section import SectionSerializer
from user.serializers import UserBasicInfoSerializer
from user.constants import UserRoleChoices
from purchase_order.serializers import OrderMiniSerializer as POMiniSerializer
from client.serializers import OrderMiniSerializer as COMiniSerializer


class TaskTaggedObjectSerializer(BaseModelSerializer):
    content_type = ContentTypeByNameSerializer()

    class Meta:
        model = TaskTaggedObject
        exclude = ["task"]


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


class TaskMiniSerializer(BaseModelSerializer):
    representor_serializers = {
        "assignee": UserBasicInfoSerializer,
    }

    class Meta:
        model = Task
        fields = [
            "id",
            "name",
            "status",
            "assignee",
        ]


class TaskSerializer(BaseModelSerializer):
    from billing.serializers import BillMiniSerializer

    representor_serializers = {
        "assignee": UserBasicInfoSerializer,
        "assigned_by": UserBasicInfoSerializer,
        # "project": ProjectMiniSerializer,
        "revisions": TaskRevisionSerializer,
        "depends_on": TaskMiniSerializer,
        "parent": TaskMiniSerializer,
        "section": SectionSerializer,
        "purchase_order": POMiniSerializer,
        "customer_order": COMiniSerializer,
        "billing": BillMiniSerializer,
    }
    count_subtasks = serializers.IntegerField(read_only=True)
    count_completed_subtasks = serializers.IntegerField(read_only=True)
    count_action_required = serializers.IntegerField(read_only=True)
    count_revisions = serializers.IntegerField(read_only=True)
    tagged_objects = TaskTaggedObjectSerializer(
        many=True, required=False, allow_empty=True, allow_null=True
    )

    timer_elapsed_total = serializers.DurationField(read_only=True)
    latest_revision = serializers.SerializerMethodField(
        method_name="get_latest_revision"
    )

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

    def get_latest_revision(self, obj):
        prefetched_revisions = getattr(obj, "prefetched_revisions", None)
        if prefetched_revisions is None:
            prefetched_cache = getattr(obj, "_prefetched_objects_cache", {})
            prefetched_revisions = prefetched_cache.get("revisions")
        if prefetched_revisions is not None:
            latest_revision = max(
                prefetched_revisions, key=lambda rev: rev.created_at, default=None
            )
        else:
            latest_revision = obj.revisions.order_by("-created_at").first()
        return TaskRevisionSerializer(latest_revision).data if latest_revision else None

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
        project = instance.project

        if instance.parent:
            project = instance.parent.project
        elif instance.parent_version:
            project = instance.parent_version.project

        data["project"] = ProjectMiniSerializer(project).data if project else None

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
        for ai_field in [
            "ai_suggestion_status",
            "ai_suggested_name",
            "ai_suggested_description",
            "ai_suggested_priority",
            "ai_suggestion_created_at",
            "ai_suggestion_reason",
        ]:
            data.pop(ai_field, None)
        if tagged_objects := instance.tagged_objects.all():
            data["tagged_objects"] = TaskTaggedObjectSerializer(
                tagged_objects, many=True
            ).data
        else:
            data["tagged_objects"] = []
        return data

    def create(self, validated_data: dict):
        tagged_objects = validated_data.pop("tagged_objects", [])
        task = super().create(validated_data)
        to_create_tagged_objects = [
            TaskTaggedObject(**data | {"task": task}) for data in tagged_objects
        ]
        TaskTaggedObject.objects.bulk_create(to_create_tagged_objects)
        return task

    def update(self, instance, validated_data: dict):
        tagged_objects = validated_data.pop("tagged_objects", None)
        instance = super().update(instance, validated_data)

        if tagged_objects is None:
            return instance

        instance.tagged_objects.all().delete()
        if tagged_objects:
            to_create_tagged_objects = [
                TaskTaggedObject(**data | {"task": instance}) for data in tagged_objects
            ]
            TaskTaggedObject.objects.bulk_create(to_create_tagged_objects)
        return instance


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
        ref_name = "task_update_serializer"

    def validate_status(self, value):
        instance: Task | None = self.instance
        user = self.context["request"].user
        if not instance:
            return value
        if not (
            has_task_status_change_permission(
                task=instance,
                status=value,
                role=user.role,
            )
            or instance.assigned_by == user
        ):
            raise ValidationError("You dont have the permission to set this status!")
        return value

    def save(self, **kwargs):
        instance: Task | None = self.instance

        if instance and (instance.parent or instance.parent_version):
            old_status = instance.status
            super().save(**kwargs)
            if instance.status != old_status:
                # If status changed, update parent task status accordingly
                parent_task = instance.parent or instance.parent_version
                if parent_task:
                    subtasks = parent_task.subtasks.exclude(
                        status__in=[TaskStatusChoices.ARCHIVED]
                    )
                    if subtasks.exists():
                        if all(
                            subtask.status == TaskStatusChoices.COMPLETED
                            for subtask in subtasks
                        ):
                            parent_task.status = TaskStatusChoices.COMPLETED
                        elif any(
                            subtask.status == TaskStatusChoices.IN_PROGRESS
                            for subtask in subtasks
                        ):
                            parent_task.status = TaskStatusChoices.IN_PROGRESS
                        else:
                            parent_task.status = TaskStatusChoices.PENDING
                    else:
                        parent_task.status = TaskStatusChoices.PENDING
                    parent_task.save()

        else:
            super().save(**kwargs)
            if instance.status in [
                TaskStatusChoices.COMPLETED,
                TaskStatusChoices.CANCELLED,
                TaskStatusChoices.ARCHIVED,
            ]:
                instance.subtasks.exclude(status=TaskStatusChoices.ARCHIVED).update(
                    status=instance.status
                )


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


class TaskStatusTrackingSerializer(BaseModelSerializer):
    representor_serializers = {
        "created_by": UserBasicInfoSerializer,
        "new_assignee": UserBasicInfoSerializer,
        "old_assignee": UserBasicInfoSerializer,
    }

    class Meta:
        model = TaskStatusTracking
        fields = "__all__"
        ignore_always_exclude_fields = ["created_at", "created_by"]


class TimeTrackerSerializer(BaseModelSerializer):
    representor_serializers = {
        "user": UserBasicInfoSerializer,
        "task": TaskMiniSerializer,
    }
    total_minutes = serializers.SerializerMethodField()

    class Meta:
        model = TimeTracker
        fields = "__all__"
        ignore_always_exclude_fields = ["created_at", "created_by"]

    def get_total_minutes(self, obj):
        return obj.total_minutes()
