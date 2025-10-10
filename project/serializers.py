from rest_framework import serializers
from app.utils.serializers import BaseModelSerializer
from project.models import Project, Task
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
    class Meta:
        model = Task
        fields = "__all__"

    def to_representation(self, instance):
        data = super().to_representation(instance)
        data["assignee"] = (
            UserBasicInfoSerializer(instance.assignee).data
            if instance.assignee
            else None
        )
        data["assigned_by"] = (
            UserBasicInfoSerializer(instance.assigned_by).data
            if instance.assigned_by
            else None
        )
        return data


class TaskAssignmentSerializer(BaseModelSerializer):
    """serializer to assign the task to"""

    assigned_by = serializers.HiddenField(default=serializers.CurrentUserDefault())

    class Meta:
        model = Task
        fields = ["id", "assignee", "assigned_by"]
