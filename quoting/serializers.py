from app.utils import as_money
from decimal import Decimal
from django.db import transaction
from rest_framework import serializers
from user.models import User, Address
from project.models import Project
from inventory.models import Product
from purchase_order.models import Vendor, VendorService
from project.models.catalog import MerchItem
from quoting.models import (
    Quote,
    QuoteLineItem,
    QuoteServiceLine,
    PricingRule,
    ShippingMarkupRule,
    Proposal,
    ProposalInterview,
    ProposalStatusChoices,
    ProposalTemplate,
)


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


class ProductMiniSerializer(serializers.ModelSerializer):
    class Meta:
        model = Product
        fields = ["id", "name", "sku"]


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


class QuoteLineItemSerializer(serializers.ModelSerializer):
    product = ProductMiniSerializer(read_only=True)
    product_id = serializers.PrimaryKeyRelatedField(
        source="product",
        queryset=Product.objects.all(),
        write_only=True,
        required=False,
        allow_null=True,
    )

    vendor = VendorMiniSerializer(read_only=True)
    vendor_id = serializers.PrimaryKeyRelatedField(
        source="vendor",
        queryset=Vendor.objects.all(),
        write_only=True,
        required=False,
        allow_null=True,
    )

    pricing_rule = PricingRuleMiniSerializer(read_only=True)
    pricing_rule_id = serializers.PrimaryKeyRelatedField(
        source="pricing_rule",
        queryset=PricingRule.objects.all(),
        write_only=True,
        required=False,
        allow_null=True,
    )

    margin_amount = serializers.SerializerMethodField()
    margin_percent = serializers.SerializerMethodField()
    rule_formula = serializers.CharField(
        source="pricing_rule.formula_display", read_only=True, default=""
    )
    rule_name = serializers.CharField(
        source="pricing_rule.name", read_only=True, default=""
    )
    color = serializers.CharField(
        required=False,
        allow_blank=True,
        allow_null=True,
        default="",
        max_length=128,
    )

    class Meta:
        model = QuoteLineItem
        fields = [
            "id",
            "product",
            "product_id",
            "vendor",
            "vendor_id",
            "pricing_rule",
            "pricing_rule_id",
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

    def validate_color(self, value):
        return value or ""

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


class QuoteServiceLineSerializer(serializers.ModelSerializer):
    vendor_service = VendorServiceMiniSerializer(read_only=True)
    vendor_service_id = serializers.PrimaryKeyRelatedField(
        source="vendor_service",
        queryset=VendorService.objects.all(),
        write_only=True,
        required=False,
        allow_null=True,
    )

    class Meta:
        model = QuoteServiceLine
        fields = [
            "id",
            "vendor_service",
            "vendor_service_id",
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


class QuoteNestedProposalSerializer(serializers.ModelSerializer):
    class Meta:
        model = Proposal
        fields = [
            "id",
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


class QuoteSerializer(serializers.ModelSerializer):
    client = UserMiniSerializer(read_only=True)
    client_id = serializers.PrimaryKeyRelatedField(
        source="client",
        queryset=User.objects.all(),
        write_only=True,
    )

    project = ProjectMiniSerializer(read_only=True, allow_null=True)
    project_id = serializers.PrimaryKeyRelatedField(
        source="project",
        queryset=Project.objects.all(),
        write_only=True,
        required=False,
        allow_null=True,
    )

    prepared_by = UserMiniSerializer(read_only=True)
    prepared_by_id = serializers.PrimaryKeyRelatedField(
        source="prepared_by",
        queryset=User.objects.all(),
        write_only=True,
        required=False,
        allow_null=True,
    )

    ship_to_address = AddressMiniSerializer(read_only=True, allow_null=True)
    ship_to_address_id = serializers.PrimaryKeyRelatedField(
        source="ship_to_address",
        queryset=Address.objects.all(),
        write_only=True,
        required=False,
        allow_null=True,
    )

    parent_quote = serializers.SerializerMethodField()

    line_items = QuoteLineItemSerializer(many=True, read_only=True)
    line_items_data = QuoteLineItemSerializer(
        many=True, write_only=True, required=False, source="line_items"
    )

    service_lines = QuoteServiceLineSerializer(many=True, read_only=True)
    service_lines_data = QuoteServiceLineSerializer(
        many=True, write_only=True, required=False, source="service_lines"
    )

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
            "client_id",
            "client_name",
            "project",
            "project_id",
            "prepared_by",
            "prepared_by_id",
            "prepared_by_name",
            "ship_to_address",
            "ship_to_address_id",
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
            "line_items",
            "line_items_data",
            "service_lines",
            "service_lines_data",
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

    @transaction.atomic
    def create(self, validated_data):
        line_items_data = validated_data.pop("line_items", [])
        service_lines_data = validated_data.pop("service_lines", [])

        quote = Quote.objects.create(**validated_data)

        for item in line_items_data:
            QuoteLineItem.objects.create(quote=quote, **item)

        for service in service_lines_data:
            QuoteServiceLine.objects.create(quote=quote, **service)

        quote.recalculate_totals()
        return quote

    @transaction.atomic
    def update(self, instance, validated_data):
        line_items_data = validated_data.pop("line_items", None)
        service_lines_data = validated_data.pop("service_lines", None)

        for attr, value in validated_data.items():
            setattr(instance, attr, value)
        instance.save()

        if line_items_data is not None:
            instance.line_items.all().delete()
            for item in line_items_data:
                QuoteLineItem.objects.create(quote=instance, **item)

        if service_lines_data is not None:
            instance.service_lines.all().delete()
            for service in service_lines_data:
                QuoteServiceLine.objects.create(quote=instance, **service)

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


class QuoteListSerializer(serializers.ModelSerializer):
    client = UserMiniSerializer(read_only=True)
    project = ProjectMiniSerializer(read_only=True)
    prepared_by = UserMiniSerializer(read_only=True)
    ship_to_address = AddressMiniSerializer(read_only=True)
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


class MerchItemMiniSerializer(serializers.ModelSerializer):
    class Meta:
        model = MerchItem
        fields = ["id", "name"]


class ProposalTemplateSerializer(serializers.ModelSerializer):
    merch_items = MerchItemMiniSerializer(many=True, read_only=True)
    merch_item_ids = serializers.PrimaryKeyRelatedField(
        many=True,
        queryset=MerchItem.objects.all(),
        source="merch_items",
        write_only=True,
        required=False,
    )
    created_by = UserMiniSerializer(read_only=True)
    thumbnail_url = serializers.SerializerMethodField()

    class Meta:
        model = ProposalTemplate
        fields = [
            "id",
            "name",
            "description",
            "template_type",
            "merch_items",
            "merch_item_ids",
            "thumbnail",
            "thumbnail_url",
            "html_design",
            "json_design",
            "created_by",
            "created_at",
        ]
        read_only_fields = ["id", "created_by", "created_at"]

    def validate(self, attrs):
        # merch_items only required for merchandise/mixed templates
        template_type = attrs.get(
            "template_type",
            self.instance.template_type if self.instance else "merchandise",
        )
        merch_items = attrs.get("merch_items")
        if template_type in ("merchandise", "mixed") and merch_items is not None and not merch_items:
            raise serializers.ValidationError(
                {"merch_item_ids": "Merchandise templates require at least one merch item."}
            )
        return attrs

    def get_thumbnail_url(self, obj):
        if not obj.thumbnail:
            return None
        request = self.context.get("request")
        if request:
            return request.build_absolute_uri(obj.thumbnail.url)
        return obj.thumbnail.url


class ProposalTemplateListSerializer(serializers.ModelSerializer):
    merch_items = MerchItemMiniSerializer(many=True, read_only=True)
    created_by_name = serializers.CharField(source="created_by.name", read_only=True)
    thumbnail_url = serializers.SerializerMethodField()

    class Meta:
        model = ProposalTemplate
        fields = [
            "id",
            "name",
            "description",
            "template_type",
            "merch_items",
            "thumbnail_url",
            "created_by",
            "created_by_name",
            "created_at",
        ]

    def get_thumbnail_url(self, obj):
        if not obj.thumbnail:
            return None
        request = self.context.get("request")
        if request:
            return request.build_absolute_uri(obj.thumbnail.url)
        return obj.thumbnail.url


class ProposalSerializer(serializers.ModelSerializer):
    quote = serializers.PrimaryKeyRelatedField(
        queryset=Quote.objects.all(),
        required=False,
        allow_null=True,
    )
    quote_code = serializers.SerializerMethodField()
    client = UserMiniSerializer(read_only=True)
    client_id = serializers.PrimaryKeyRelatedField(
        source="client",
        queryset=User.objects.filter(role="client"),
        write_only=True,
        required=False,
        allow_null=True,
    )
    password = serializers.CharField(
        write_only=True,
        required=False,
        allow_blank=True,
        trim_whitespace=False,
    )

    class Meta:
        model = Proposal
        fields = [
            "id",
            "public_token",
            "quote",
            "quote_code",
            "client",
            "client_id",
            "title",
            "client_email",
            "html_design",
            "json_design",
            "status",
            "revision_comment",
            "approved_at",
            "rejected_at",
            "sent_at",
            "failed_at",
            "revision_at",
            "expired_at",
            "converted_at",
            "send_error",
            "approved_line_item_ids",
            "approved_service_line_ids",
            "expiry_date",
            "is_password_protected",
            "password",
            "created_at",
            "updated_at",
        ]
        read_only_fields = [
            "id",
            "public_token",
            "status",
            "revision_comment",
            "approved_at",
            "rejected_at",
            "sent_at",
            "failed_at",
            "revision_at",
            "expired_at",
            "converted_at",
            "send_error",
            "approved_line_item_ids",
            "approved_service_line_ids",
            "created_at",
            "updated_at",
        ]

    def get_quote_code(self, obj):
        if obj.quote_id is None:
            return None
        return obj.quote.code

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance is not None:
            editable_statuses = (
                ProposalStatusChoices.DRAFT,
                ProposalStatusChoices.FAILED,
            )
            if (
                self.instance.status not in editable_statuses
                or self.instance.quote_id is not None
            ):
                self.fields["quote"].read_only = True

    def validate(self, attrs):
        quote = attrs.get("quote")
        if quote is None and self.instance is not None:
            quote = self.instance.quote
        if self.instance is None and quote and Proposal.objects.filter(quote=quote).exists():
            raise serializers.ValidationError(
                {"quote": "This quote already has a proposal."}
            )
        editable_statuses = (
            ProposalStatusChoices.DRAFT,
            ProposalStatusChoices.FAILED,
        )
        if self.instance and self.instance.status not in editable_statuses:
            errors = {}
            if (
                "html_design" in attrs
                and attrs["html_design"] != self.instance.html_design
            ):
                errors["html_design"] = (
                    "Proposal HTML cannot be changed after it has been sent."
                )
            if (
                "json_design" in attrs
                and attrs.get("json_design") != self.instance.json_design
            ):
                errors["json_design"] = (
                    "Proposal design cannot be changed after it has been sent."
                )
            if errors:
                raise serializers.ValidationError(errors)
        return attrs

    def _configure_password(self, proposal: Proposal, validated_data: dict) -> str | None:
        password_provided = "password" in validated_data
        password = validated_data.pop("password", None) if password_provided else None
        is_protected = validated_data.get(
            "is_password_protected",
            proposal.is_password_protected,
        )
        proposal.is_password_protected = is_protected

        if not is_protected:
            proposal.password_encrypted = ""
            return None

        if password_provided and password:
            proposal.set_proposal_password(password)
            return None

        if proposal.password_encrypted:
            return None

        generated = proposal.generate_password()
        proposal.set_proposal_password(generated)
        return generated

    def create(self, validated_data):
        proposal = Proposal()
        generated = self._configure_password(proposal, validated_data)
        for attr, value in validated_data.items():
            setattr(proposal, attr, value)
        proposal.save()
        if generated:
            proposal._generated_password = generated
        return proposal

    def update(self, instance, validated_data):
        generated = self._configure_password(instance, validated_data)
        for attr, value in validated_data.items():
            setattr(instance, attr, value)
        instance.save()
        if generated:
            instance._generated_password = generated
        return instance

    def to_representation(self, instance):
        data = super().to_representation(instance)
        generated = getattr(instance, "_generated_password", None)
        if generated:
            data["password"] = generated
        return data


class ProposalPasswordVerifySerializer(serializers.Serializer):
    password = serializers.CharField(trim_whitespace=False)


class ProposalListSerializer(serializers.ModelSerializer):
    quote_code = serializers.SerializerMethodField()

    class Meta:
        model = Proposal
        fields = [
            "id",
            "quote",
            "quote_code",
            "client",
            "title",
            "client_email",
            "status",
            "is_password_protected",
            "sent_at",
            "failed_at",
            "send_error",
            "approved_at",
            "rejected_at",
            "revision_at",
            "expired_at",
            "converted_at",
            "expiry_date",
            "created_at",
        ]

    def get_quote_code(self, obj):
        if obj.quote_id is None:
            return None
        return obj.quote.code


class ProposalRevisionSerializer(serializers.Serializer):
    comment = serializers.CharField(allow_blank=False, trim_whitespace=True)


class ProposalPartialApprovalSerializer(serializers.Serializer):
    approved_line_item_ids = serializers.ListField(
        child=serializers.IntegerField(min_value=1),
        required=False,
        allow_empty=True,
    )
    approved_service_line_ids = serializers.ListField(
        child=serializers.IntegerField(min_value=1),
        required=False,
        allow_empty=True,
    )


# ---------------------------------------------------------------------------
# Proposal Interview
# ---------------------------------------------------------------------------


class ProposalInterviewDetailSerializer(serializers.ModelSerializer):
    """Read interview answers + AI-generated sections."""

    client_name = serializers.SerializerMethodField()
    client_email = serializers.SerializerMethodField()
    source = serializers.CharField(read_only=True)
    sections = serializers.SerializerMethodField()

    class Meta:
        model = ProposalInterview
        fields = [
            "id",
            "title",
            "primary_type",
            "source",
            "quote_id",
            "proposal_id",
            "client_id",
            "client_name",
            "client_email",
            "answers",
            "generated_sections",
            "sections",
            "created_at",
            "updated_at",
        ]
        read_only_fields = [
            "id",
            "title",
            "primary_type",
            "source",
            "quote_id",
            "proposal_id",
            "client_id",
            "client_name",
            "client_email",
            "answers",
            "generated_sections",
            "sections",
            "created_at",
            "updated_at",
        ]

    def get_client_name(self, obj):
        return obj.client.name if obj.client else ""

    def get_client_email(self, obj):
        return obj.client.email if obj.client else ""

    def get_sections(self, obj):
        from quoting.services.proposal_interview import to_sections_array

        return to_sections_array(obj.generated_sections)


class ProposalInterviewSubmitSerializer(serializers.Serializer):
    """
    One-shot submit: client/quote + all answers → GrapesJS proposal.
    Single form, no layers, no draft/resume.
    """

    quote_id = serializers.IntegerField(required=False, allow_null=True)
    client_id = serializers.IntegerField(required=False, allow_null=True)
    client_email = serializers.EmailField(required=False, allow_blank=True)
    client_name = serializers.CharField(required=False, allow_blank=True, max_length=255)
    title = serializers.CharField(required=False, allow_blank=True, max_length=500)
    answers = serializers.DictField(required=True)
    template_id = serializers.IntegerField(required=False, allow_null=True)

    def validate(self, attrs):
        quote_id = attrs.get("quote_id")
        client_id = attrs.get("client_id")
        client_email = (attrs.get("client_email") or "").strip()

        if not quote_id and not client_id and not client_email:
            raise serializers.ValidationError(
                "Provide quote_id, client_id, or client_email."
            )
        return attrs


class ProposalInterviewExtractFromFirefliesSerializer(serializers.Serializer):
    """
    Extract partial proposal-interview answers from Fireflies meeting transcript(s).
    Read-only — does not create an interview or proposal.
    """

    meeting_db_ids = serializers.ListField(
        child=serializers.IntegerField(min_value=1),
        required=False,
        allow_empty=True,
        default=list,
    )
    fireflies_ids = serializers.ListField(
        child=serializers.CharField(max_length=100),
        required=False,
        allow_empty=True,
        default=list,
    )

    def validate(self, attrs):
        meeting_db_ids = attrs.get("meeting_db_ids") or []
        fireflies_ids = [fid.strip() for fid in (attrs.get("fireflies_ids") or []) if fid and str(fid).strip()]
        attrs["fireflies_ids"] = fireflies_ids
        if not meeting_db_ids and not fireflies_ids:
            raise serializers.ValidationError(
                "Provide meeting_db_ids and/or fireflies_ids."
            )
        return attrs
