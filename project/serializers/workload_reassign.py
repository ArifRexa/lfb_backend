from __future__ import annotations

from rest_framework import serializers


class WorkloadReassignItemSerializer(serializers.Serializer):
    task_id = serializers.IntegerField(required=False)
    draft_id = serializers.IntegerField(required=False)
    draft_task_id = serializers.CharField(required=False, allow_blank=False)
    new_assignee_id = serializers.IntegerField()

    def validate(self, attrs):
        has_task = attrs.get("task_id") is not None
        has_draft = attrs.get("draft_id") is not None
        if has_task and has_draft:
            raise serializers.ValidationError(
                "Provide either task_id or draft_id, not both."
            )
        if not has_task and not has_draft:
            raise serializers.ValidationError(
                "Each reassignment requires task_id or draft_id."
            )
        if has_draft and not attrs.get("draft_task_id"):
            raise serializers.ValidationError(
                {"draft_task_id": "Required for tentative reassignments."}
            )
        return attrs


class WorkloadReassignSerializer(serializers.Serializer):
    """Single reassignment or batch via reassignments list."""

    task_id = serializers.IntegerField(required=False)
    draft_id = serializers.IntegerField(required=False)
    draft_task_id = serializers.CharField(required=False, allow_blank=False)
    new_assignee_id = serializers.IntegerField(required=False)
    reassignments = WorkloadReassignItemSerializer(many=True, required=False)

    def validate(self, attrs):
        batch = attrs.get("reassignments")
        if batch:
            return attrs
        if attrs.get("new_assignee_id") is None:
            raise serializers.ValidationError(
                {"new_assignee_id": "Required for a single reassignment."}
            )
        item = WorkloadReassignItemSerializer(data=attrs)
        item.is_valid(raise_exception=True)
        return attrs

    def get_reassignments_list(self) -> list[dict]:
        if self.validated_data.get("reassignments"):
            return list(self.validated_data["reassignments"])
        return [
            {
                k: self.validated_data[k]
                for k in ("task_id", "draft_id", "draft_task_id", "new_assignee_id")
                if k in self.validated_data
            }
        ]
