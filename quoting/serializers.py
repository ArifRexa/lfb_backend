from decimal import Decimal
from rest_framework import serializers
from quoting.models import (
    Quote,
    QuoteLineItem,
    QuoteServiceLine,
    PricingRule,
    ShippingMarkupRule,
)


class PricingRuleSerializer(serializers.ModelSerializer):
    class Meta:
        model = PricingRule
        fields = "__all__"


class ShippingMarkupRuleSerializer(serializers.ModelSerializer):
    class Meta:
        model = ShippingMarkupRule
        fields = "__all__"


class QuoteLineItemSerializer(serializers.ModelSerializer):
    margin_amount = serializers.SerializerMethodField()
    margin_percent = serializers.SerializerMethodField()
    rule_formula = serializers.CharField(
        source="pricing_rule.formula_display", read_only=True, default=""
    )
    rule_name = serializers.CharField(
        source="pricing_rule.name", read_only=True, default=""
    )

    class Meta:
        model = QuoteLineItem
        fields = [
            "id",
            "quote",
            "product",
            "vendor",
            "pricing_rule",
            "description",
            "sku",
            "color",
            "size",
            "category",
            "quantity",
            # Cost components
            "blank_cost",
            "print_cost",
            "tagging_cost",
            "decoration_cost",
            "item_cost",
            # Range / override
            "range_price",
            "fee_overrides",
            # Calculated
            "assembled_cost",
            "client_unit_price",
            "is_price_override",
            "override_price",
            "one_time_fee_total",
            "line_total",
            # Enriched
            "margin_amount",
            "margin_percent",
            "rule_formula",
            "rule_name",
            "created_at",
            "updated_at",
        ]
        read_only_fields = [
            "id",
            "assembled_cost",
            "client_unit_price",
            "one_time_fee_total",
            "line_total",
            "created_at",
            "updated_at",
        ]

    def get_margin_amount(self, obj):
        revenue = obj.client_unit_price * obj.quantity
        cost = obj.assembled_cost * obj.quantity
        return str((revenue - cost).quantize(Decimal("0.01")))

    def get_margin_percent(self, obj):
        cost = obj.assembled_cost * obj.quantity
        if cost > 0:
            revenue = obj.client_unit_price * obj.quantity
            return str(((revenue - cost) / cost * 100).quantize(Decimal("0.01")))
        return "0.00"


class QuoteServiceLineSerializer(serializers.ModelSerializer):
    class Meta:
        model = QuoteServiceLine
        fields = [
            "id",
            "quote",
            "vendor_service",
            "description",
            "quantity",
            "vendor_rate",
            "client_rate",
            "markup_method",
            "markup_value",
            "line_total",
            "created_at",
            "updated_at",
        ]
        read_only_fields = [
            "id",
            "client_rate",
            "line_total",
            "created_at",
            "updated_at",
        ]


class QuoteSerializer(serializers.ModelSerializer):
    line_items = QuoteLineItemSerializer(many=True, read_only=True)
    service_lines = QuoteServiceLineSerializer(many=True, read_only=True)
    client_name = serializers.CharField(source="client.name", read_only=True)
    prepared_by_name = serializers.CharField(
        source="prepared_by.name", read_only=True, default=""
    )
    total_margin = serializers.SerializerMethodField()

    class Meta:
        model = Quote
        fields = [
            "id",
            "code",
            "title",
            "client",
            "client_name",
            "project",
            "prepared_by",
            "prepared_by_name",
            "notes",
            "client_message",
            "subtotal",
            "shipping_estimate",
            "shipping_cost",
            "tax_rate",
            "tax_amount",
            "total",
            "status",
            "quote_date",
            "expiry_date",
            "sent_at",
            "approved_at",
            "rejected_at",
            "converted_at",
            "converted_order",
            "version",
            "parent_quote",
            "ship_to_address",
            "line_items",
            "service_lines",
            "total_margin",
            "created_at",
            "updated_at",
        ]
        read_only_fields = [
            "id",
            "code",
            "subtotal",
            "tax_amount",
            "total",
            "sent_at",
            "approved_at",
            "rejected_at",
            "converted_at",
            "converted_order",
            "created_at",
            "updated_at",
        ]

    def get_total_margin(self, obj):
        revenue = obj.total
        cost = Decimal("0.00")
        for li in obj.line_items.all():
            cost += li.assembled_cost * li.quantity
        cost += obj.shipping_cost
        for sl in obj.service_lines.all():
            cost += sl.vendor_rate * sl.quantity
        margin = revenue - cost
        return {
            "amount": str(margin.quantize(Decimal("0.01"))),
            "percent": str(
                (
                    (margin / cost * 100).quantize(Decimal("0.01"))
                    if cost > 0
                    else Decimal("0.00")
                )
            ),
        }


class QuoteListSerializer(serializers.ModelSerializer):
    client_name = serializers.CharField(source="client.name", read_only=True)
    item_count = serializers.SerializerMethodField()

    class Meta:
        model = Quote
        fields = [
            "id",
            "code",
            "title",
            "client",
            "client_name",
            "status",
            "total",
            "quote_date",
            "expiry_date",
            "item_count",
            "created_at",
        ]

    def get_item_count(self, obj):
        return obj.line_items.count()


# --- Utility serializers for calculate endpoints ---


class PriceCalcRequestSerializer(serializers.Serializer):
    category = serializers.CharField(default="shirts")
    blank_cost = serializers.DecimalField(
        max_digits=16, decimal_places=2, required=False, default=Decimal("0")
    )
    print_cost = serializers.DecimalField(
        max_digits=16, decimal_places=2, required=False, default=Decimal("0")
    )
    tagging_cost = serializers.DecimalField(
        max_digits=16, decimal_places=2, required=False, default=Decimal("0")
    )
    decoration_cost = serializers.DecimalField(
        max_digits=16, decimal_places=2, required=False, default=Decimal("0")
    )
    item_cost = serializers.DecimalField(
        max_digits=16, decimal_places=2, required=False, default=Decimal("0")
    )
    range_price = serializers.DecimalField(
        max_digits=16, decimal_places=2, required=False, allow_null=True
    )
    quantity = serializers.IntegerField(default=1)


class ShippingCalcRequestSerializer(serializers.Serializer):
    actual_cost = serializers.DecimalField(max_digits=16, decimal_places=2)
