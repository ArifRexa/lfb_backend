from __future__ import annotations

from datetime import date, timedelta

from django.utils import timezone
from rest_framework import serializers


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
