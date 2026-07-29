from __future__ import annotations

from calendar import monthrange
from datetime import date, timedelta
from typing import Any

from django.utils import timezone
from rest_framework import serializers

MAX_REPORT_SPAN_DAYS = 366 * 5
PERIOD_CHOICES = (
    "this_month",
    "last_month",
    "monthly",
    "quarterly",
    "yearly",
    "ytd",
    "custom",
)


class ProposalPipelineQuerySerializer(serializers.Serializer):
    date_from = serializers.DateField(required=False)
    date_to = serializers.DateField(required=False)
    period = serializers.ChoiceField(
        choices=PERIOD_CHOICES,
        required=False,
        default="this_month",
    )
    year = serializers.IntegerField(min_value=1900, max_value=9998, required=False)
    month = serializers.IntegerField(min_value=1, max_value=12, required=False)
    quarter = serializers.IntegerField(min_value=1, max_value=4, required=False)

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        date_from = attrs.get("date_from")
        date_to = attrs.get("date_to")
        period = attrs.get("period", "this_month")
        today = timezone.localdate()
        has_explicit_dates = date_from is not None or date_to is not None

        if has_explicit_dates:
            if date_from is None or date_to is None:
                raise serializers.ValidationError(
                    "Both date_from and date_to are required for a custom range."
                )
            if any(
                attrs.get(field) is not None for field in ("year", "month", "quarter")
            ):
                raise serializers.ValidationError(
                    "year, month, and quarter cannot be combined with explicit dates."
                )
            resolved_period = "custom"
        elif period == "custom":
            raise serializers.ValidationError(
                "period=custom requires both date_from and date_to."
            )
        elif period == "this_month":
            if any(
                attrs.get(field) is not None for field in ("year", "month", "quarter")
            ):
                raise serializers.ValidationError(
                    "this_month cannot be combined with year, month, or quarter."
                )
            date_from = today.replace(day=1)
            date_to = today
            resolved_period = period
        elif period == "last_month":
            if any(
                attrs.get(field) is not None for field in ("year", "month", "quarter")
            ):
                raise serializers.ValidationError(
                    "last_month cannot be combined with year, month, or quarter."
                )
            last_day_previous_month = today.replace(day=1) - timedelta(days=1)
            date_from = last_day_previous_month.replace(day=1)
            date_to = last_day_previous_month
            resolved_period = period
        elif period == "monthly":
            if attrs.get("quarter") is not None:
                raise serializers.ValidationError(
                    {"quarter": "quarter can only be used with period=quarterly."}
                )
            year = attrs.get("year", today.year)
            month = attrs.get("month", today.month)
            date_from = date(year, month, 1)
            date_to = date(year, month, monthrange(year, month)[1])
            resolved_period = period
        elif period == "quarterly":
            if attrs.get("month") is not None:
                raise serializers.ValidationError(
                    {"month": "month can only be used with period=monthly."}
                )
            year = attrs.get("year", today.year)
            quarter = attrs.get("quarter", ((today.month - 1) // 3) + 1)
            first_month = ((quarter - 1) * 3) + 1
            last_month = first_month + 2
            date_from = date(year, first_month, 1)
            date_to = date(year, last_month, monthrange(year, last_month)[1])
            resolved_period = period
        elif period == "yearly":
            if attrs.get("month") is not None or attrs.get("quarter") is not None:
                raise serializers.ValidationError(
                    "yearly cannot be combined with month or quarter."
                )
            year = attrs.get("year", today.year)
            date_from = date(year, 1, 1)
            date_to = date(year, 12, 31)
            resolved_period = period
        else:  # ytd
            if attrs.get("month") is not None or attrs.get("quarter") is not None:
                raise serializers.ValidationError(
                    "ytd cannot be combined with month or quarter."
                )
            year = attrs.get("year", today.year)
            date_from = date(year, 1, 1)
            date_to = today if year == today.year else date(year, 12, 31)
            resolved_period = period

        if date_to < date_from:
            raise serializers.ValidationError(
                {"date_to": "date_to must be on or after date_from."}
            )
        if date_to.year > 9998:
            raise serializers.ValidationError(
                {"date_to": "date_to must be in or before 9998."}
            )
        if (date_to - date_from).days > MAX_REPORT_SPAN_DAYS:
            raise serializers.ValidationError(
                f"The selected report period cannot exceed {MAX_REPORT_SPAN_DAYS} days."
            )

        attrs["resolved_date_from"] = date_from
        attrs["resolved_date_to"] = date_to
        attrs["resolved_period"] = resolved_period
        attrs["resolved_label"] = self._period_label(
            resolved_period, date_from, date_to
        )
        return attrs

    @staticmethod
    def _period_label(selection: str, date_from: date, date_to: date) -> str:
        if selection in {"this_month", "last_month", "monthly"}:
            label = date_from.strftime("%B %Y")
            return f"{label} (month-to-date)" if selection == "this_month" else label
        if selection == "quarterly":
            quarter = ((date_from.month - 1) // 3) + 1
            return f"Q{quarter} {date_from.year}"
        if selection == "yearly":
            return str(date_from.year)
        if selection == "ytd":
            return f"YTD {date_from.year}"
        return f"{date_from:%b %d, %Y} - {date_to:%b %d, %Y}"


def _money_field() -> serializers.DecimalField:
    return serializers.DecimalField(
        max_digits=16,
        decimal_places=3,
        coerce_to_string=False,
        read_only=True,
    )


class ProposalPipelinePeriodSerializer(serializers.Serializer):
    selection = serializers.ChoiceField(choices=PERIOD_CHOICES, read_only=True)
    label = serializers.CharField(read_only=True)
    date_from = serializers.DateField(read_only=True)
    date_to = serializers.DateField(read_only=True)


class ProposalPipelineMetricsSerializer(serializers.Serializer):
    proposals_sent_count = serializers.IntegerField(read_only=True)
    proposals_sent_value = _money_field()
    proposals_won_count = serializers.IntegerField(read_only=True)
    proposals_won_value = _money_field()
    proposals_lost_count = serializers.IntegerField(read_only=True)
    proposals_lost_value = _money_field()
    win_rate = serializers.FloatField(read_only=True)
    avg_deal_size = _money_field()
    avg_time_to_close_days = serializers.FloatField(read_only=True)
    pipeline_value = _money_field()


class ProposalPipelineFunnelStageSerializer(serializers.Serializer):
    count = serializers.IntegerField(read_only=True)
    conversion_from_previous_pct = serializers.FloatField(
        allow_null=True, read_only=True
    )
    dropoff_from_previous_count = serializers.IntegerField(
        allow_null=True, read_only=True
    )
    dropoff_from_previous_pct = serializers.FloatField(
        allow_null=True, read_only=True
    )


class ProposalPipelineDropoffSerializer(serializers.Serializer):
    from_stage = serializers.CharField(read_only=True)
    to_stage = serializers.CharField(read_only=True)
    label = serializers.CharField(read_only=True)
    count = serializers.IntegerField(read_only=True)
    percentage = serializers.FloatField(read_only=True)


class ProposalPipelineLossReasonSerializer(serializers.Serializer):
    key = serializers.CharField(read_only=True)
    label = serializers.CharField(read_only=True)
    count = serializers.IntegerField(read_only=True)
    value = _money_field()


class ProposalPipelineFunnelSerializer(serializers.Serializer):
    draft = ProposalPipelineFunnelStageSerializer(read_only=True)
    sent = ProposalPipelineFunnelStageSerializer(read_only=True)
    approved = ProposalPipelineFunnelStageSerializer(read_only=True)
    converted = ProposalPipelineFunnelStageSerializer(read_only=True)
    dropoffs = ProposalPipelineDropoffSerializer(many=True, read_only=True)
    biggest_dropoff = ProposalPipelineDropoffSerializer(
        allow_null=True, read_only=True
    )
    loss_reasons = ProposalPipelineLossReasonSerializer(many=True, read_only=True)
    biggest_loss_reason = ProposalPipelineLossReasonSerializer(
        allow_null=True, read_only=True
    )


class ProposalPipelineStaleItemSerializer(serializers.Serializer):
    id = serializers.IntegerField(read_only=True)
    title = serializers.CharField(read_only=True)
    client_id = serializers.IntegerField(allow_null=True, read_only=True)
    client_name = serializers.CharField(allow_null=True, read_only=True)
    value = _money_field()
    sent_at = serializers.DateTimeField(allow_null=True, read_only=True)
    days_waiting = serializers.IntegerField(read_only=True)


class ProposalPipelineStaleSerializer(serializers.Serializer):
    count = serializers.IntegerField(read_only=True)
    total_value = _money_field()
    message = serializers.CharField(read_only=True)
    items = ProposalPipelineStaleItemSerializer(many=True, read_only=True)


class ProposalPipelineReportSerializer(serializers.Serializer):
    period = ProposalPipelinePeriodSerializer(read_only=True)
    metrics = ProposalPipelineMetricsSerializer(read_only=True)
    funnel = ProposalPipelineFunnelSerializer(read_only=True)
    stale_proposals = ProposalPipelineStaleSerializer(read_only=True)
