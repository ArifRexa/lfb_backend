from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from django.utils import timezone
from rest_framework import serializers

from user.models import User
from user.serializers import UserBasicInfoSerializer


def _current_iso_week() -> tuple[date, date]:
    """Monday–Sunday of the current local week."""
    today = timezone.localdate()
    start = today - timedelta(days=today.weekday())
    end = start + timedelta(days=6)
    return start, end


class SwimlaneQuerySerializer(serializers.Serializer):
    start_date = serializers.DateField(required=False)
    end_date = serializers.DateField(required=False)
    group_by = serializers.ChoiceField(
        choices=["person", "client", "vertical"],
        default="person",
        required=False,
    )
    sort_by = serializers.ChoiceField(
        choices=["utilization", "name", "role"],
        default="utilization",
        required=False,
    )
    include_pipeline = serializers.BooleanField(required=False, default=False)
    include_tentative = serializers.BooleanField(required=False, default=True)

    def validate(self, attrs):
        start = attrs.get("start_date")
        end = attrs.get("end_date")
        if start is None and end is None:
            start, end = _current_iso_week()
            attrs["start_date"] = start
            attrs["end_date"] = end
        elif start is None or end is None:
            raise serializers.ValidationError(
                {
                    "start_date": "Provide both start_date and end_date, or omit both.",
                    "end_date": "Provide both start_date and end_date, or omit both.",
                }
            )
        elif end < start:
            raise serializers.ValidationError(
                {"end_date": "Must be on or after start_date."}
            )
        return attrs


class WorkloadAnalyzeRequestSerializer(serializers.Serializer):
    target_utilization_pct = serializers.FloatField(min_value=0, max_value=200)
    include_pipeline = serializers.BooleanField(required=False, default=False)
    include_tentative = serializers.BooleanField(required=False, default=True)
    start_date = serializers.DateField(required=False)
    end_date = serializers.DateField(required=False)

    def validate(self, attrs):
        start = attrs.get("start_date")
        end = attrs.get("end_date")
        if start is None and end is None:
            start, end = _current_iso_week()
            attrs["start_date"] = start
            attrs["end_date"] = end
        elif start is None or end is None:
            raise serializers.ValidationError(
                {
                    "start_date": "Provide both start_date and end_date, or omit both.",
                    "end_date": "Provide both start_date and end_date, or omit both.",
                }
            )
        elif end < start:
            raise serializers.ValidationError(
                {"end_date": "Must be on or after start_date."}
            )
        return attrs


class WorkloadAnalyzeMoveSerializer(serializers.Serializer):
    """Expand from_user_id / to_user_id into UserBasicInfoSerializer objects."""
    move_type = serializers.CharField()
    task_id = serializers.IntegerField()
    task_name = serializers.CharField(required=False)
    from_user = serializers.SerializerMethodField()
    to_user = serializers.SerializerMethodField()
    hours = serializers.FloatField(required=False)
    shift_days = serializers.IntegerField(required=False)
    phase1_hours = serializers.FloatField(required=False)
    phase2_hours = serializers.FloatField(required=False)
    impact = serializers.DictField(required=False)
    summary = serializers.CharField(required=False)
    rank = serializers.IntegerField(required=False)
    recommendation_id = serializers.CharField(required=False)

    def _user_data(self, user_id: int | None) -> dict[str, Any] | None:
        if user_id is None:
            return None
        users_by_id: dict[int, User] = self.context.get("users_by_id", {})
        user = users_by_id.get(user_id)
        if user is None:
            return None
        return UserBasicInfoSerializer(user, context=self.context).data

    def get_from_user(self, obj: dict[str, Any]) -> dict[str, Any] | None:
        return self._user_data(obj.get("from_user_id"))

    def get_to_user(self, obj: dict[str, Any]) -> dict[str, Any] | None:
        return self._user_data(obj.get("to_user_id"))


class WorkloadAnalyzeResponseSerializer(serializers.Serializer):
    """Serialize analyze payload; nest user objects on moves."""
    period = serializers.DictField()
    target_utilization_pct = serializers.FloatField()
    include_pipeline = serializers.BooleanField()
    members_over_target = serializers.ListField()
    moveable_tasks = serializers.ListField()
    moves = WorkloadAnalyzeMoveSerializer(many=True)
    recommendations = WorkloadAnalyzeMoveSerializer(many=True)
    summary = serializers.DictField()
    limitations = serializers.ListField()
