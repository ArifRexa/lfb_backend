from rest_framework import serializers
from app.utils.serializers import BaseModelSerializer
from library.serializers import AssetSerializer
from project.models import Project, Task, TaskAsset
from user.serializers import UserBasicInfoSerializer


class ProjectSerializer(BaseModelSerializer):
    class Meta:
        model = Project
        fields = "__all__"
        extra_kwargs = {
            "pending_at": {"read_only": True},
            "owner_approved_at": {"read_only": True},
            "in_progress_at": {"read_only": True},
            "review_at": {"read_only": True},
            "revision_at": {"read_only": True},
            "approved_at": {"read_only": True},
            "completed_at": {"read_only": True},
            "cancelled_at": {"read_only": True},
        }


class TaskSerializer(BaseModelSerializer):
    representor_serializers = {
        "assignee": UserBasicInfoSerializer,
        "assigned_by": UserBasicInfoSerializer,
    }

    subtask_count = serializers.IntegerField(read_only=True)

    class Meta:
        model = Task
        fields = "__all__"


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
