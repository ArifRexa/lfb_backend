from rest_framework import serializers

from app.utils.serializers import BaseModelSerializer
from project.models import TaskPlanFeedback


class TaskPlanFeedbackSerializer(BaseModelSerializer):
    """Standard ModelSerializer for a single plan-feedback row."""

    class Meta:
        model = TaskPlanFeedback
        fields = "__all__"
        read_only_fields = (
            "id",
            "project",
            "reviewed_by",
            "review_session_id",
            "created_at",
            "updated_at",
            "is_active",
        )


class TaskPlanFeedbackBulkCreateSerializer(serializers.Serializer):
    """
    Bulk create wrapper for POST /projects/{id}/plan-feedback/.

    All rows share review_session_id; project and reviewed_by come from
    the view context / request.user.
    """

    review_session_id = serializers.UUIDField()
    feedback = TaskPlanFeedbackSerializer(many=True)

    def create(self, validated_data: dict) -> list[TaskPlanFeedback]:
        project = self.context["project"]
        reviewed_by = self.context["request"].user
        session_id = validated_data["review_session_id"]

        rows = [
            TaskPlanFeedback(
                project=project,
                reviewed_by=reviewed_by,
                review_session_id=session_id,
                **item,
            )
            for item in validated_data["feedback"]
        ]
        return TaskPlanFeedback.objects.bulk_create(rows)
