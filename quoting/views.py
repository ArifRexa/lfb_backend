from decimal import Decimal
from rest_framework import viewsets, status
from rest_framework.decorators import action
from rest_framework.response import Response
from django_filters.rest_framework import DjangoFilterBackend
from rest_framework.filters import SearchFilter, OrderingFilter
from django.core.exceptions import ValidationError
from rest_framework import serializers
from drf_spectacular.utils import (
    extend_schema,
    extend_schema_view,
    inline_serializer,
    OpenApiResponse,
)

from quoting.models import (
    Quote, QuoteLineItem, QuoteServiceLine,
    PricingRule, ShippingMarkupRule, QuoteStatusChoices,
)
from quoting.serializers import (
    QuoteSerializer, QuoteListSerializer,
    QuoteLineItemSerializer, QuoteServiceLineSerializer,
    PricingRuleSerializer, ShippingMarkupRuleSerializer,
    PriceCalcRequestSerializer, ShippingCalcRequestSerializer,
)
from quoting.services.pricing_engine import QuoteConverter


@extend_schema_view(
    send_to_client=extend_schema(
        request=None,
        responses={
            200: QuoteSerializer,
            400: OpenApiResponse(description="Cannot send quote in current status"),
        },
    ),
    approve=extend_schema(
        request=None,
        responses={
            200: QuoteSerializer,
            400: OpenApiResponse(description="Cannot approve quote in current status"),
        },
    ),
    reject=extend_schema(
        request=None,
        responses={200: QuoteSerializer},
    ),
    request_revision=extend_schema(
        request=None,
        responses={200: QuoteSerializer},
    ),
    convert_to_order=extend_schema(
        request=None,
        responses={
            200: inline_serializer(
                name="QuoteConvertToOrderResponse",
                fields={
                    "quote_code": serializers.CharField(),
                    "client_order_id": serializers.IntegerField(),
                    "purchase_order_ids": serializers.ListField(
                        child=serializers.IntegerField()
                    ),
                },
            ),
            400: OpenApiResponse(description="Conversion failed"),
        },
    ),
    create_revision=extend_schema(
        request=None,
        responses={201: QuoteSerializer},
    ),
)
class QuoteViewSet(viewsets.ModelViewSet):
    queryset = Quote.objects.select_related("client", "prepared_by", "project").prefetch_related(
        "line_items", "line_items__pricing_rule", "service_lines"
    )
    serializer_class = QuoteSerializer
    filter_backends = [DjangoFilterBackend, SearchFilter, OrderingFilter]
    filterset_fields = ["status", "client", "project"]
    search_fields = ["code", "title", "client__name"]
    ordering = ["-created_at"]

    def get_serializer_class(self):
        if self.action == "list":
            return QuoteListSerializer
        return QuoteSerializer

    @action(detail=True, methods=["post"])
    def send_to_client(self, request, pk=None):
        quote = self.get_object()
        if quote.status not in [QuoteStatusChoices.DRAFT, QuoteStatusChoices.PENDING_REVIEW]:
            return Response({"error": f"Cannot send quote in '{quote.status}' status"}, status=status.HTTP_400_BAD_REQUEST)
        quote.status = QuoteStatusChoices.SENT
        quote.save()
        return Response(QuoteSerializer(quote).data)

    @action(detail=True, methods=["post"])
    def approve(self, request, pk=None):
        quote = self.get_object()
        if quote.status != QuoteStatusChoices.SENT:
            return Response({"error": f"Cannot approve quote in '{quote.status}' status"}, status=status.HTTP_400_BAD_REQUEST)
        quote.status = QuoteStatusChoices.APPROVED
        quote.save()
        return Response(QuoteSerializer(quote).data)

    @action(detail=True, methods=["post"])
    def reject(self, request, pk=None):
        quote = self.get_object()
        quote.status = QuoteStatusChoices.REJECTED
        quote.save()
        return Response(QuoteSerializer(quote).data)

    @action(detail=True, methods=["post"])
    def request_revision(self, request, pk=None):
        quote = self.get_object()
        quote.status = QuoteStatusChoices.REVISION_REQUESTED
        quote.save()
        return Response(QuoteSerializer(quote).data)

    @action(detail=True, methods=["post"])
    def convert_to_order(self, request, pk=None):
        quote = self.get_object()
        try:
            result = QuoteConverter.convert_to_order(quote)
            return Response({
                "quote_code": result["quote"].code,
                "client_order_id": result["client_order"].pk,
                "purchase_order_ids": [po.pk for po in result["purchase_orders"]],
            })
        except (ValueError, ValidationError) as e:
            if isinstance(e, ValidationError):
                detail = e.message_dict if hasattr(e, "message_dict") else e.messages
            else:
                detail = str(e)
            return Response({"error": detail}, status=status.HTTP_400_BAD_REQUEST)

    @action(detail=True, methods=["post"])
    def create_revision(self, request, pk=None):
        original = self.get_object()
        new_quote = Quote.objects.create(
            client=original.client, project=original.project,
            prepared_by=original.prepared_by, title=original.title,
            notes=original.notes, client_message=original.client_message,
            tax_rate=original.tax_rate, shipping_cost=original.shipping_cost,
            shipping_estimate=original.shipping_estimate,
            ship_to_address=original.ship_to_address,
            status=QuoteStatusChoices.DRAFT,
            version=original.version + 1, parent_quote=original,
        )
        for li in original.line_items.all():
            li.pk = None
            li.quote = new_quote
            li.save()
        for sl in original.service_lines.all():
            sl.pk = None
            sl.quote = new_quote
            sl.save()
        new_quote.recalculate_totals()
        return Response(QuoteSerializer(new_quote).data, status=status.HTTP_201_CREATED)

    @extend_schema(
        operation_id="quote_calculate_price",
        summary="Preview quote line pricing",
        description="Calculates client pricing for a line item without saving anything.",
        request=PriceCalcRequestSerializer,
        responses={
            200: inline_serializer(
                name="QuotePriceCalcResponse",
                fields={
                    "category": serializers.CharField(),
                    "rule_name": serializers.CharField(),
                    "formula": serializers.CharField(),
                    "assembled_cost": serializers.CharField(),
                    "client_unit_price": serializers.CharField(),
                    "quantity": serializers.IntegerField(),
                    "line_subtotal": serializers.CharField(),
                    "one_time_fees": serializers.CharField(),
                    "line_total": serializers.CharField(),
                    "margin_per_unit": serializers.CharField(),
                },
            ),
            400: OpenApiResponse(description="No active pricing rule found for category"),
        },
    )
    @action(detail=False, methods=["post"])
    def calculate_price(self, request):
        """Preview price calculation without saving."""
        ser = PriceCalcRequestSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        d = ser.validated_data
        rule = PricingRule.objects.filter(category=d["category"], is_active=True).first()
        if not rule:
            return Response({"error": f"No pricing rule for category '{d['category']}'"}, status=status.HTTP_400_BAD_REQUEST)

        components = {k: d[k] for k in ["blank_cost", "print_cost", "tagging_cost", "decoration_cost", "item_cost"] if d.get(k)}
        assembled = sum(components.values())
        unit_price = rule.calculate_unit_price(components, d.get("range_price"))
        qty = d["quantity"]
        fees = rule.calculate_one_time_fees()

        return Response({
            "category": d["category"],
            "rule_name": rule.name,
            "formula": rule.formula_display,
            "assembled_cost": str(assembled),
            "client_unit_price": str(unit_price),
            "quantity": qty,
            "line_subtotal": str(unit_price * qty),
            "one_time_fees": str(fees),
            "line_total": str(unit_price * qty + fees),
            "margin_per_unit": str(unit_price - assembled),
        })

    @extend_schema(
        operation_id="quote_calculate_shipping",
        summary="Preview shipping markup",
        description="Calculates client facing shipping cost from actual shipping cost.",
        request=ShippingCalcRequestSerializer,
        responses={
            200: inline_serializer(
                name="QuoteShippingCalcResponse",
                fields={
                    "actual_cost": serializers.CharField(),
                    "client_cost": serializers.CharField(),
                    "markup_amount": serializers.CharField(),
                },
            ),
        },
    )
    @action(detail=False, methods=["post"])
    def calculate_shipping(self, request):
        ser = ShippingCalcRequestSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        rule = ShippingMarkupRule.objects.filter(is_active=True).first()
        actual = ser.validated_data["actual_cost"]
        if rule:
            client_cost = rule.calculate(actual)
        else:
            client_cost = (actual * Decimal("1.15") + Decimal("2.00")).quantize(Decimal("0.01"))
        return Response({
            "actual_cost": str(actual),
            "client_cost": str(client_cost),
            "markup_amount": str(client_cost - actual),
        })


class QuoteLineItemViewSet(viewsets.ModelViewSet):
    serializer_class = QuoteLineItemSerializer
    filter_backends = [DjangoFilterBackend]
    filterset_fields = ["quote"]

    def get_queryset(self):
        return QuoteLineItem.objects.select_related("product", "vendor", "pricing_rule")

    def perform_create(self, serializer):
        instance = serializer.save()
        instance.quote.recalculate_totals()

    def perform_update(self, serializer):
        instance = serializer.save()
        instance.quote.recalculate_totals()

    def perform_destroy(self, instance):
        quote = instance.quote
        instance.delete()
        quote.recalculate_totals()


class QuoteServiceLineViewSet(viewsets.ModelViewSet):
    serializer_class = QuoteServiceLineSerializer
    filter_backends = [DjangoFilterBackend]
    filterset_fields = ["quote"]

    def get_queryset(self):
        return QuoteServiceLine.objects.select_related("vendor_service")

    def perform_create(self, serializer):
        instance = serializer.save()
        instance.quote.recalculate_totals()

    def perform_update(self, serializer):
        instance = serializer.save()
        instance.quote.recalculate_totals()

    def perform_destroy(self, instance):
        quote = instance.quote
        instance.delete()
        quote.recalculate_totals()


class PricingRuleViewSet(viewsets.ModelViewSet):
    queryset = PricingRule.objects.filter(is_active=True)
    serializer_class = PricingRuleSerializer


class ShippingMarkupRuleViewSet(viewsets.ModelViewSet):
    queryset = ShippingMarkupRule.objects.all()
    serializer_class = ShippingMarkupRuleSerializer
