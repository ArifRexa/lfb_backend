from __future__ import annotations

from calendar import monthrange
from datetime import date, timedelta
from typing import Any

from django.utils import timezone
from drf_spectacular.utils import extend_schema_serializer
from rest_framework import serializers

from user.constants import UserRoleChoices

UTILIZATION_STATUS_CHOICES = (
    "above_target",
    "below_target",
    "significantly_below_target",
    "leadership",
    "not_applicable",
)
STATUS_BAND_CHOICES = ("green", "yellow", "red", "neutral")
TREND_DIRECTION_CHOICES = (
    "improving",
    "declining",
    "stable",
    "insufficient_data",
)
TREND_HEALTH_CHOICES = ("healthy", "needs_attention", "not_applicable")
MAX_REPORT_SPAN_DAYS = 366 * 5


class TeamUtilizationQuerySerializer(serializers.Serializer):
    date_from = serializers.DateField(required=False)
    date_to = serializers.DateField(required=False)
    period = serializers.ChoiceField(
        choices=(
            "this_month",
            "last_month",
            "monthly",
            "quarterly",
            "yearly",
            "ytd",
            "custom",
        ),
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
        return f"{date_from:%b %d, %Y}–{date_to:%b %d, %Y}"


def response_decimal_field(*, allow_null: bool = False) -> serializers.DecimalField:
    return serializers.DecimalField(
        max_digits=24,
        decimal_places=2,
        allow_null=allow_null,
        coerce_to_string=False,
        read_only=True,
    )


class UtilizationWarningSerializer(serializers.Serializer):
    code = serializers.CharField(read_only=True)
    message = serializers.CharField(read_only=True)
    count = serializers.IntegerField(allow_null=True, read_only=True)
    amount = response_decimal_field(allow_null=True)


class UtilizationPeriodSerializer(serializers.Serializer):
    selection = serializers.ChoiceField(
        choices=(
            "this_month",
            "last_month",
            "monthly",
            "quarterly",
            "yearly",
            "ytd",
            "custom",
        ),
        read_only=True,
    )
    label = serializers.CharField(read_only=True)
    date_from = serializers.DateField(read_only=True)
    date_to = serializers.DateField(read_only=True)
    inclusive = serializers.BooleanField(read_only=True)


class UtilizationTargetSerializer(serializers.Serializer):
    utilization_rate = response_decimal_field()
    significantly_below_rate = response_decimal_field()
    overloaded_rate = response_decimal_field()


class AvailabilityMetadataSerializer(serializers.Serializer):
    calculation = serializers.CharField(read_only=True)
    daily_hours = response_decimal_field()
    weekly_hours = response_decimal_field()
    ooo_applied = serializers.BooleanField(read_only=True)
    ooo_source = serializers.CharField(allow_null=True, read_only=True)


class RevenueAttributionMetadataSerializer(serializers.Serializer):
    basis = serializers.CharField(read_only=True)
    statuses = serializers.ListField(child=serializers.CharField(), read_only=True)
    method = serializers.CharField(read_only=True)
    zero_billable_behavior = serializers.CharField(read_only=True)
    currency_code = serializers.CharField(read_only=True)
    currency_symbol = serializers.CharField(read_only=True)
    source_revenue = response_decimal_field()
    attributed_revenue = response_decimal_field()
    excluded_contributor_revenue = response_decimal_field()
    unallocated_revenue = response_decimal_field()


class MonthlyUtilizationPointSerializer(serializers.Serializer):
    month = serializers.CharField(read_only=True)
    label = serializers.CharField(read_only=True)
    date_from = serializers.DateField(read_only=True)
    date_to = serializers.DateField(read_only=True)
    available_hours = response_decimal_field()
    ooo_hours = response_decimal_field()
    billable_hours = response_decimal_field()
    non_billable_hours = response_decimal_field()
    untracked_hours = response_decimal_field()
    utilization_rate = response_decimal_field(allow_null=True)
    weighted_utilization_rate = response_decimal_field(allow_null=True)
    status = serializers.ChoiceField(choices=UTILIZATION_STATUS_CHOICES, read_only=True)
    status_label = serializers.CharField(read_only=True)
    status_band = serializers.ChoiceField(choices=STATUS_BAND_CHOICES, read_only=True)
    is_partial_month = serializers.BooleanField(read_only=True)


class UtilizationMetricsSerializer(serializers.Serializer):
    available_hours = response_decimal_field()
    ooo_hours = response_decimal_field()
    billable_hours = response_decimal_field()
    non_billable_hours = response_decimal_field()
    total_tracked_hours = response_decimal_field()
    untracked_hours = response_decimal_field()
    utilization_rate = response_decimal_field(allow_null=True)
    weighted_utilization_rate = response_decimal_field(allow_null=True)
    status = serializers.ChoiceField(choices=UTILIZATION_STATUS_CHOICES, read_only=True)
    status_label = serializers.CharField(read_only=True)
    status_band = serializers.ChoiceField(choices=STATUS_BAND_CHOICES, read_only=True)
    total_revenue = response_decimal_field()
    revenue_per_hour = response_decimal_field(allow_null=True)
    trend_direction = serializers.ChoiceField(
        choices=TREND_DIRECTION_CHOICES, read_only=True
    )
    trend_health = serializers.ChoiceField(choices=TREND_HEALTH_CHOICES, read_only=True)
    trend_summary = serializers.CharField(read_only=True)
    monthly_trend = MonthlyUtilizationPointSerializer(many=True, read_only=True)


class TeamUtilizationMemberSerializer(UtilizationMetricsSerializer):
    user_id = serializers.IntegerField(read_only=True)
    name = serializers.CharField(read_only=True)
    email = serializers.EmailField(read_only=True)
    role = serializers.ChoiceField(choices=UserRoleChoices.choices, read_only=True)
    role_label = serializers.CharField(read_only=True)
    dashboard_role = serializers.CharField(allow_blank=True, read_only=True)
    category = serializers.ChoiceField(choices=("team", "leadership"), read_only=True)
    included_in_team_average = serializers.BooleanField(read_only=True)
    is_overloaded = serializers.BooleanField(read_only=True)


class TeamUtilizationSummarySerializer(UtilizationMetricsSerializer):
    category = serializers.ChoiceField(choices=("team", "leadership"), read_only=True)
    calculation = serializers.CharField(read_only=True)
    member_count = serializers.IntegerField(read_only=True)


@extend_schema_serializer(many=False)
class TeamUtilizationResponseSerializer(serializers.Serializer):
    period = UtilizationPeriodSerializer(read_only=True)
    target = UtilizationTargetSerializer(read_only=True)
    availability = AvailabilityMetadataSerializer(read_only=True)
    revenue_attribution = RevenueAttributionMetadataSerializer(read_only=True)
    team_average = TeamUtilizationSummarySerializer(read_only=True)
    leadership_summary = TeamUtilizationSummarySerializer(read_only=True)
    results = TeamUtilizationMemberSerializer(many=True, read_only=True)
    warnings = UtilizationWarningSerializer(many=True, read_only=True)
