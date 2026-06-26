from django.core.exceptions import ValidationError, ObjectDoesNotExist
from rest_framework import serializers
from app.utils.serializers import BaseModelSerializer, ContentTypeByNameSerializer
from library.serializers import AssetSerializer
from project.constants import TaskStatusChoices
from project.models import (
    Project,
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
from user.models import User
from user.constants import UserRoleChoices
from client.serializers import ShipmentMiniSerializer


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


class TaskItemSerializer(BaseModelSerializer):
    task_id = serializers.IntegerField(source="id", read_only=True)
    task_name = serializers.CharField(source="name", read_only=True)
    project_id = serializers.IntegerField(read_only=True)
    project_name = serializers.CharField(source="project.name", read_only=True)
    # customer_order_id = serializers.IntegerField(read_only=True)
    # purchase_order_id = serializers.IntegerField(read_only=True)
    assignee_name = serializers.CharField(source="assignee.name", read_only=True)

    class Meta:
        model = Task
        fields = [
            "task_id",
            "task_name",
            "project_id",
            "project_name",
            "customer_order_id",
            "purchase_order_id",
            "status",
            "assignee_name",
        ]


class RunningTaskSerializer(serializers.ModelSerializer):
    project_id = serializers.IntegerField(read_only=True)
    project_name = serializers.CharField(source="project.name", read_only=True)
    assignee_id = serializers.IntegerField(read_only=True)
    assignee_name = serializers.CharField(source="assignee.name", read_only=True)

    class Meta:
        model = Task
        fields = [
            "id",
            "name",
            "status",
            "project_id",
            "project_name",
            "assignee_id",
            "assignee_name",
            "timer_started_at",
            "timer_elapsed",
            "is_timer_running",
        ]


class ClientWiseTaskSerializer(BaseModelSerializer):
    client_id = serializers.IntegerField(source="id", read_only=True)
    client_name = serializers.CharField(source="name", read_only=True)
    total_tasks = serializers.IntegerField(read_only=True)
    completed_tasks = serializers.IntegerField(read_only=True)
    completion_percentage = serializers.FloatField(read_only=True)
    tasks = serializers.SerializerMethodField()

    class Meta:
        model = User
        fields = [
            "client_id",
            "client_name",
            "total_tasks",
            "completed_tasks",
            "completion_percentage",
            "tasks",
        ]

    def get_tasks(self, obj):
        tasks = []
        for project in getattr(obj, "clientwise_projects", []):
            tasks.extend(getattr(project, "clientwise_tasks", []))
        tasks.sort(key=lambda task: task.id)
        return TaskItemSerializer(tasks, many=True, context=self.context).data


class TaskSerializer(BaseModelSerializer):
    @property
    def representor_serializers(self):
        from billing.serializers import BillMiniSerializer
        from client.serializers import OrderMiniSerializer as COMiniSerializer
        from purchase_order.serializers.order import (
            OrderMiniSerializer as POMiniSerializer,
        )
        from billing.serializers import InvoiceTaskLineMiniSerializer

        return {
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
            "shipment": ShipmentMiniSerializer,
            "invoice_task_line": InvoiceTaskLineMiniSerializer,
        }

    count_subtasks = serializers.IntegerField(read_only=True)
    count_completed_subtasks = serializers.IntegerField(read_only=True)
    count_action_required = serializers.IntegerField(read_only=True)
    count_revisions = serializers.IntegerField(read_only=True)
    count_files = serializers.IntegerField(read_only=True)
    tagged_objects = TaskTaggedObjectSerializer(
        many=True, required=False, allow_empty=True, allow_null=True
    )

    timer_elapsed_total = serializers.DurationField(read_only=True)
    latest_revision = serializers.SerializerMethodField(
        method_name="get_latest_revision"
    )
    customer_order_date = serializers.DateField(required=False, allow_null=True)
    desired_delivery_date = serializers.DateField(required=False, allow_null=True)
    in_hands_date = serializers.DateField(required=False, allow_null=True)
    invoice_task_line = serializers.SerializerMethodField()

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
            "production_stage_updated_at",
            "customer_order_date",
            "desired_delivery_date",
            "in_hands_date",
            "invoice_task_line",
        ]

    def get_invoice_task_line(self, obj):
        try:
            line = obj.invoice_task_line
        except ObjectDoesNotExist:
            return None
        from billing.serializers import InvoiceTaskLineMiniSerializer

        return InvoiceTaskLineMiniSerializer(line, context=self.context).data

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

        if validated_data:
            for attr, value in validated_data.items():
                setattr(instance, attr, value)
            instance.save(update_fields=list(validated_data.keys()))

        if tagged_objects is None:
            return instance

        instance.tagged_objects.all().delete()
        if tagged_objects:
            to_create_tagged_objects = [
                TaskTaggedObject(**data | {"task": instance}) for data in tagged_objects
            ]
            TaskTaggedObject.objects.bulk_create(to_create_tagged_objects)
        return instance


class ProjectWiseTaskSerializer(BaseModelSerializer):
    project_id = serializers.IntegerField(source="id", read_only=True)
    project_name = serializers.CharField(source="name", read_only=True)
    total_tasks = serializers.IntegerField(read_only=True)
    completed_tasks = serializers.IntegerField(read_only=True)
    completion_percentage = serializers.FloatField(read_only=True)
    tasks = serializers.SerializerMethodField()

    class Meta:
        model = Project
        fields = [
            "project_id",
            "project_name",
            "total_tasks",
            "completed_tasks",
            "completion_percentage",
            "tasks",
        ]

    def get_tasks(self, obj):
        tasks = list(getattr(obj, "projectwise_tasks", []))
        tasks.sort(key=lambda task: task.id)
        return TaskItemSerializer(tasks, many=True, context=self.context).data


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


class TaskProjectUsersSerializer(BaseModelSerializer):
    """serializer to represent the associated users of a task"""

    representor_serializers = {
        "assigned_by": UserBasicInfoSerializer,
        "assignee": UserBasicInfoSerializer,
        "project": ProjectMiniSerializer,
    }

    class Meta:
        model = Task
        fields = ["id", "name", "status", "assigned_by", "assignee", "project"]


class UserWiseTimerElapsedTotalBreakdownSerializer(serializers.Serializer):
    id = serializers.IntegerField(read_only=True)
    name = serializers.CharField(read_only=True)
    total_duration = serializers.DurationField(read_only=True)
    total_minutes = serializers.SerializerMethodField()
    timer_breakdown = serializers.ListField(child=serializers.DictField())

    def get_total_minutes(self, obj):
        total_duration = obj.get("total_duration") if isinstance(obj, dict) else None
        if not total_duration:
            return 0
        return int(total_duration.total_seconds() // 60)


class UserWiseRunningTimeTrackerSerializer(serializers.Serializer):
    user_id = serializers.IntegerField(source="id", read_only=True)
    user_name = serializers.CharField(source="name", read_only=True)
    running_time_trackers = TimeTrackerSerializer(many=True, read_only=True)


class ActiveTaskTimeTrackerTaskSerializer(serializers.Serializer):
    task_name = serializers.CharField(read_only=True)
    task_id = serializers.IntegerField(read_only=True)
    task_total_duration = serializers.CharField(read_only=True)
    tracker_total_duration = serializers.CharField(read_only=True)


class ActiveTaskTimeTrackerSerializer(serializers.Serializer):
    id = serializers.IntegerField(read_only=True)
    name = serializers.CharField(read_only=True)
    tasks = ActiveTaskTimeTrackerTaskSerializer(many=True, read_only=True)


class TaskOrderRowSerializer(serializers.Serializer):
    id = serializers.IntegerField(min_value=1)
    order = serializers.IntegerField(min_value=0)


class ProductionTimelineSerializer(serializers.Serializer):
    """READ ONLY Serializer for production timeline data."""

    id = serializers.IntegerField()
    code = serializers.CharField()
    client = serializers.DictField(source="_client")
    task = serializers.DictField(source="_task")
    purchase_orders = serializers.ListField(source="_purchase_orders")
    shipments = serializers.ListField(source="_shipments")
    order_date = serializers.DateField()
    due_date = serializers.DateField()
    delivery_date = serializers.DateField()
