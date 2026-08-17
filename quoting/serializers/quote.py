from decimal import Decimal

from django.db import transaction
from rest_framework import serializers

from app.utils import as_money
from app.utils.serializers import BaseModelSerializer
from inventory.models import Product
from inventory.serializers import MiniProductSerializer
from project.models import Project
from purchase_order.models import Vendor, VendorService
from quoting.models import (
    PricingRule,
    Proposal,
    Quote,
    QuoteLineItem,
    QuoteServiceLine,
    ShippingMarkupRule,
)
from user.models import Address, User


class UserMiniSerializer(serializers.ModelSerializer):
    class Meta:
        model = User
        fields = ["id", "name", "username", "email", "phone"]


class ProjectMiniSerializer(serializers.ModelSerializer):
    class Meta:
        model = Project
        fields = ["id", "name"]


class AddressMiniSerializer(serializers.ModelSerializer):
    class Meta:
        model = Address
        fields = [
            "id",
            "name",
            "email",
            "address_line1",
            "address_line2",
            "city",
            "state",
            "postal_code",
        ]


class VendorMiniSerializer(serializers.ModelSerializer):
    class Meta:
        model = Vendor
        fields = ["id", "name"]


class PricingRuleMiniSerializer(serializers.ModelSerializer):
    class Meta:
        model = PricingRule
        fields = ["id", "name", "category"]


class VendorServiceMiniSerializer(serializers.ModelSerializer):
    class Meta:
        model = VendorService
        fields = ["id", "name"]


class PricingRuleSerializer(serializers.ModelSerializer):
    class Meta:
        model = PricingRule
        fields = "__all__"


class ShippingMarkupRuleSerializer(serializers.ModelSerializer):
    class Meta:
        model = ShippingMarkupRule
        fields = "__all__"


class QuoteLineItemSerializer(BaseModelSerializer):
    id = serializers.IntegerField(required=False)
    representor_serializers = {
        "product": MiniProductSerializer,
        "vendor": VendorMiniSerializer,
        "pricing_rule": PricingRuleMiniSerializer,
    }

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
            "custom_design",
            "category",
            "quantity",
            "blank_cost",
            "print_cost",
            "tagging_cost",
            "decoration_cost",
            "item_cost",
            "range_price",
            "fee_overrides",
            "assembled_cost",
            "client_unit_price",
            "is_price_override",
            "override_price",
            "one_time_fee_total",
            "line_total",
            "margin_amount",
            "margin_percent",
            "rule_formula",
            "rule_name",
            "created_at",
            "updated_at",
        ]
        extra_kwargs = {
            "quote": {"required": False},
            "description": {"required": False, "allow_blank": True},
        }
        read_only_fields = [
            "assembled_cost",
            "client_unit_price",
            "one_time_fee_total",
            "line_total",
            "created_at",
            "updated_at",
        ]
        validators = []

    def to_internal_value(self, data):
        # Nested many=True children are not given `.initial_data`; stash the
        # raw item so validate() can tell omitted fields from model defaults.
        self._raw_item = data if isinstance(data, dict) else {}
        return super().to_internal_value(data)

    def validate(self, attrs):
        product = attrs.get("product", getattr(self.instance, "product", None))
        initial = getattr(self, "_raw_item", None)
        if not isinstance(initial, dict):
            initial = getattr(self, "initial_data", None)
        if not isinstance(initial, dict):
            initial = {}

        if product:
            if not attrs.get("description"):
                attrs["description"] = (
                    getattr(self.instance, "description", None) or product.name
                )
            if "category" not in initial and not self.partial:
                if product.category:
                    attrs["category"] = product.category
            if "vendor" not in initial and not attrs.get("vendor"):
                if getattr(product, "supplier_id", None) and not getattr(
                    self.instance, "vendor_id", None
                ):
                    attrs["vendor"] = product.supplier

        if not attrs.get("description") and not getattr(
            self.instance, "description", None
        ):
            raise serializers.ValidationError(
                {"description": "This field is required when no product is linked."}
            )
        return attrs

    def get_margin_amount(self, obj):
        revenue = obj.client_unit_price * obj.quantity
        cost = obj.assembled_cost * obj.quantity
        return str(as_money(revenue - cost))

    def get_margin_percent(self, obj):
        cost = obj.assembled_cost * obj.quantity
        if cost > 0:
            revenue = obj.client_unit_price * obj.quantity
            return str(((revenue - cost) / cost * 100).quantize(Decimal("0.01")))
        return "0.00"


class QuoteServiceLineSerializer(BaseModelSerializer):
    id = serializers.IntegerField(required=False)
    representor_serializers = {"vendor_service": VendorServiceMiniSerializer}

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
        extra_kwargs = {"quote": {"required": False}}
        read_only_fields = [
            "client_rate",
            "line_total",
            "created_at",
            "updated_at",
        ]
        validators = []


class QuoteNestedProposalSerializer(serializers.ModelSerializer):
    class Meta:
        model = Proposal
        fields = [
            "id",
            "code",
            "public_token",
            "client_email",
            "status",
            "revision_comment",
            "expiry_date",
            "approved_at",
            "rejected_at",
            "sent_at",
            "created_at",
            "updated_at",
        ]
        read_only_fields = [
            "id",
            "code",
            "public_token",
            "client_email",
            "status",
            "revision_comment",
            "expiry_date",
            "approved_at",
            "rejected_at",
            "sent_at",
            "created_at",
            "updated_at",
        ]


class QuoteSerializer(BaseModelSerializer):
    representor_serializers = {
        "client": UserMiniSerializer,
        "project": ProjectMiniSerializer,
        "prepared_by": UserMiniSerializer,
        "ship_to_address": AddressMiniSerializer,
    }

    parent_quote = serializers.SerializerMethodField()
    line_items = QuoteLineItemSerializer(many=True, required=False)
    service_lines = QuoteServiceLineSerializer(many=True, required=False)
    client_name = serializers.CharField(source="client.name", read_only=True)
    prepared_by_name = serializers.CharField(
        source="prepared_by.name", read_only=True, default=""
    )
    total_margin = serializers.SerializerMethodField()
    proposal = serializers.SerializerMethodField()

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
            "ship_to_address",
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
            "failed_at",
            "approved_at",
            "rejected_at",
            "converted_at",
            "converted_order",
            "version",
            "parent_quote",
            "line_items",
            "service_lines",
            "total_margin",
            "proposal",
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
            "failed_at",
            "approved_at",
            "rejected_at",
            "converted_at",
            "converted_order",
            "created_at",
            "updated_at",
        ]

    def get_proposal(self, obj):
        try:
            return QuoteNestedProposalSerializer(
                obj.proposal, context=self.context
            ).data
        except Proposal.DoesNotExist:
            return None

    def _upsert_line_items(self, instance, items_data):
        if items_data is None:
            return
        if items_data == []:
            instance.line_items.all().delete()
            return

        existing = instance.line_items.in_bulk()
        for item in items_data:
            item = dict(item)
            item.pop("quote", None)
            item_id = item.pop("id", None)
            if item_id and item_id in existing:
                obj = existing.pop(item_id)
                for key, value in item.items():
                    setattr(obj, key, value)
                obj.save()
            else:
                QuoteLineItem.objects.create(quote=instance, **item)
        if existing:
            instance.line_items.filter(id__in=existing.keys()).delete()

    def _upsert_service_lines(self, instance, items_data):
        if items_data is None:
            return
        if items_data == []:
            instance.service_lines.all().delete()
            return

        existing = instance.service_lines.in_bulk()
        for item in items_data:
            item = dict(item)
            item.pop("quote", None)
            item_id = item.pop("id", None)
            if item_id and item_id in existing:
                obj = existing.pop(item_id)
                for key, value in item.items():
                    setattr(obj, key, value)
                obj.save()
            else:
                QuoteServiceLine.objects.create(quote=instance, **item)
        if existing:
            instance.service_lines.filter(id__in=existing.keys()).delete()

    @transaction.atomic
    def create(self, validated_data):
        line_items_data = validated_data.pop("line_items", [])
        service_lines_data = validated_data.pop("service_lines", [])

        quote = Quote.objects.create(**validated_data)
        self._upsert_line_items(quote, line_items_data)
        self._upsert_service_lines(quote, service_lines_data)
        quote.recalculate_totals()
        return quote

    @transaction.atomic
    def update(self, instance, validated_data):
        line_items_data = validated_data.pop("line_items", None)
        service_lines_data = validated_data.pop("service_lines", None)

        instance = super().update(instance, validated_data)
        self._upsert_line_items(instance, line_items_data)
        self._upsert_service_lines(instance, service_lines_data)
        instance.recalculate_totals()
        return instance

    def get_parent_quote(self, obj):
        if not obj.parent_quote:
            return None
        return {
            "id": obj.parent_quote.id,
            "code": obj.parent_quote.code,
            "title": obj.parent_quote.title,
        }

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
            "amount": str(as_money(margin)),
            "percent": str(
                (
                    (margin / cost * 100).quantize(Decimal("0.01"))
                    if cost > 0
                    else Decimal("0.00")
                )
            ),
        }


class QuoteListSerializer(BaseModelSerializer):
    representor_serializers = {
        "client": UserMiniSerializer,
        "project": ProjectMiniSerializer,
        "prepared_by": UserMiniSerializer,
        "ship_to_address": AddressMiniSerializer,
    }
    client_name = serializers.CharField(source="client.name", read_only=True)
    line_items = QuoteLineItemSerializer(many=True, read_only=True)
    service_lines = QuoteServiceLineSerializer(many=True, read_only=True)
    item_count = serializers.SerializerMethodField()
    proposal = serializers.SerializerMethodField()

    class Meta:
        model = Quote
        fields = [
            "id",
            "code",
            "title",
            "client",
            "project",
            "prepared_by",
            "ship_to_address",
            "client_name",
            "status",
            "total",
            "line_items",
            "service_lines",
            "quote_date",
            "expiry_date",
            "item_count",
            "proposal",
            "created_at",
        ]

    def get_item_count(self, obj):
        return obj.line_items.count()

    def get_proposal(self, obj):
        try:
            return QuoteNestedProposalSerializer(
                obj.proposal, context=self.context
            ).data
        except Proposal.DoesNotExist:
            return None


# --- Utility serializers for calculate endpoints ---


class PriceCalcRequestSerializer(serializers.Serializer):
    category = serializers.CharField(default="shirts")
    product_id = serializers.PrimaryKeyRelatedField(
        queryset=Product.objects.all(),
        required=False,
        allow_null=True,
    )
    client_id = serializers.PrimaryKeyRelatedField(
        queryset=User.objects.all(),
        required=False,
        allow_null=True,
    )
    project_id = serializers.PrimaryKeyRelatedField(
        queryset=Project.objects.all(),
        required=False,
        allow_null=True,
    )
    blank_cost = serializers.DecimalField(
        max_digits=16,
        decimal_places=3,
        required=False,
        allow_null=True,
        normalize_output=True,
    )
    print_cost = serializers.DecimalField(
        max_digits=16,
        decimal_places=3,
        required=False,
        allow_null=True,
        normalize_output=True,
    )
    tagging_cost = serializers.DecimalField(
        max_digits=16,
        decimal_places=3,
        required=False,
        allow_null=True,
        normalize_output=True,
    )
    decoration_cost = serializers.DecimalField(
        max_digits=16,
        decimal_places=3,
        required=False,
        allow_null=True,
        normalize_output=True,
    )
    item_cost = serializers.DecimalField(
        max_digits=16,
        decimal_places=3,
        required=False,
        allow_null=True,
        normalize_output=True,
    )
    range_price = serializers.DecimalField(
        max_digits=16,
        decimal_places=3,
        required=False,
        allow_null=True,
        normalize_output=True,
    )
    quantity = serializers.IntegerField(default=1)


class ShippingCalcRequestSerializer(serializers.Serializer):
    actual_cost = serializers.DecimalField(max_digits=16, decimal_places=3, normalize_output=True)


