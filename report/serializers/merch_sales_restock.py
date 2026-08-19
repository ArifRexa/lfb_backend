from __future__ import annotations

from typing import Any

from rest_framework import serializers

from report.services.merch_sales_restock import (
    MerchPeriodError,
    resolve_merch_period,
)


class CSVIntegerField(serializers.ListField):
    """Accept `1`, `1,2,3`, `1, 2, 3`, or repeated params (`?shop=1&shop=2`)."""

    default_error_messages = {"invalid": "Enter a comma-separated list of integers."}

    def __init__(self, **kwargs):
        kwargs.setdefault("child", serializers.IntegerField(min_value=1))
        kwargs.setdefault("allow_empty", True)
        super().__init__(**kwargs)

    def get_value(self, dictionary):
        if hasattr(dictionary, "getlist"):
            values = [value for value in dictionary.getlist(self.field_name) if value != ""]
            if not values:
                return serializers.empty
            if len(values) == 1:
                return values[0]
            return values
        return super().get_value(dictionary)

    def to_internal_value(self, data):
        if data in (None, ""):
            return []
        if isinstance(data, (list, tuple)):
            parts = []
            for item in data:
                parts.extend(str(item).split(","))
        else:
            parts = str(data).split(",")
        ids: list[int] = []
        for part in parts:
            part = part.strip()
            if not part:
                continue
            try:
                ids.append(int(part))
            except (TypeError, ValueError):
                self.fail("invalid")
        return ids


class MerchSalesRestockQuerySerializer(serializers.Serializer):
    period = serializers.ChoiceField(
        choices=("monthly", "quarterly"),
        required=False,
        allow_null=True,
    )
    year = serializers.IntegerField(min_value=1900, max_value=9998, required=False)
    month = serializers.IntegerField(min_value=1, max_value=12, required=False)
    quarter = serializers.IntegerField(min_value=1, max_value=4, required=False)
    company = serializers.IntegerField(min_value=1)
    shop = CSVIntegerField(
        required=False,
        default=list,
        help_text="Store/client ids. Single id or comma-separated: 1 or 1,2,3.",
    )
    product = CSVIntegerField(
        required=False,
        default=list,
        help_text="Product ids. Single id or comma-separated: 1 or 1,2,3.",
    )

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        try:
            resolved = resolve_merch_period(
                period=attrs.get("period"),
                year=attrs.get("year"),
                month=attrs.get("month"),
                quarter=attrs.get("quarter"),
            )
        except MerchPeriodError as exc:
            raise serializers.ValidationError({"period": str(exc)}) from exc

        attrs["resolved_period"] = resolved
        attrs["date_from"] = resolved["date_from"]
        attrs["date_to"] = resolved["date_to"]
        attrs["store_ids"] = attrs.get("shop") or []
        attrs["product_ids"] = attrs.get("product") or []
        return attrs


class MerchSalesRestockProductSerializer(serializers.Serializer):
    product_id = serializers.IntegerField()
    product_name = serializers.CharField()
    total_quantity_sold = serializers.DecimalField(max_digits=16, decimal_places=3)
    total_quantity_suggested = serializers.DecimalField(
        max_digits=16, decimal_places=3
    )


class MerchSalesRestockStoreSerializer(serializers.Serializer):
    client_id = serializers.IntegerField()
    store_name = serializers.CharField()
    store_email = serializers.CharField()
    company_id = serializers.IntegerField()
    products = MerchSalesRestockProductSerializer(many=True)


class MerchPeriodSerializer(serializers.Serializer):
    selection = serializers.ChoiceField(choices=("monthly", "quarterly"))
    label = serializers.CharField()
    year = serializers.IntegerField()
    month = serializers.IntegerField(allow_null=True)
    quarter = serializers.IntegerField(allow_null=True)
    date_from = serializers.DateField()
    date_to = serializers.DateField()


class AvailableMonthSerializer(serializers.Serializer):
    period = serializers.CharField()
    year = serializers.IntegerField()
    month = serializers.IntegerField()
    label = serializers.CharField()
    date_from = serializers.DateField()
    date_to = serializers.DateField()


class AvailableQuarterSerializer(serializers.Serializer):
    period = serializers.CharField()
    year = serializers.IntegerField()
    quarter = serializers.IntegerField()
    label = serializers.CharField()
    date_from = serializers.DateField()
    date_to = serializers.DateField()


class AvailablePeriodsSerializer(serializers.Serializer):
    months = AvailableMonthSerializer(many=True)
    quarters = AvailableQuarterSerializer(many=True)


class MerchSalesRestockResponseSerializer(serializers.Serializer):
    period = MerchPeriodSerializer()
    available_periods = AvailablePeriodsSerializer()
    results = MerchSalesRestockStoreSerializer(many=True)
