"""Client profitability report API views."""

from decimal import Decimal

from django.db.models import (
    Case,
    DecimalField,
    ExpressionWrapper,
    F,
    OuterRef,
    Subquery,
    Sum,
    Value,
    When,
)
from django.db.models.functions import Coalesce
from rest_framework.response import Response

from app.utils.views import BaseModelViewSet
from billing.constants import BillStatusChoices
from billing.models import Invoice
from client.models import OrderItem as ClientOrderItem
from purchase_order.models import OrderItem as PurchaseOrderItem
from user.constants import UserRoleChoices
from user.models import User


class ClientProfitabilityReportViewSet(BaseModelViewSet):
    """Basic per-client profitability report."""

    http_method_names = ["get", "head", "options"]
    ordering_fields = [
        "name",
        "revenue_type",
        "revenue",
        "product_costs",
        "service_costs",
        "shipping_costs",
        "labor_costs",
        "gross_profit",
        "net_profit",
        "gross_margin_percent",
        "net_margin_percent",
    ]
    ordering = ["name"]
    decimal_fields = (
        "revenue",
        "product_costs",
        "service_costs",
        "shipping_costs",
        "labor_costs",
        "gross_profit",
        "net_profit",
        "gross_margin_percent",
        "net_margin_percent",
    )

    def list(self, request, *args, **kwargs):
        queryset = self.filter_queryset(self.get_queryset())
        page = self.paginate_queryset(queryset)
        rows = page if page is not None else queryset
        data = [self._format_report_row(row) for row in rows]

        if page is not None:
            return self.get_paginated_response(data)
        return Response(data)

    def _format_report_row(self, row):
        for field in self.decimal_fields:
            value = row[field]
            row[field] = None if value is None else f"{value:.3f}"
        return row

    def get_queryset(self):
        invoice_total = (
            Invoice.objects.filter(
                client=OuterRef("pk"),
                status__in=[
                    BillStatusChoices.APPROVED,
                    BillStatusChoices.SENT,
                    BillStatusChoices.PAID,
                    BillStatusChoices.DEPOSITED,
                ],
            )
            .order_by()
            .values("client")
            .annotate(total=Sum("subtotal"))
            .values("total")[:1]
        )

        line_cost = ExpressionWrapper(
            F("product__unit_cost") * F("quantity"),
            output_field=DecimalField(max_digits=16, decimal_places=3),
        )
        product_cost_total = (
            ClientOrderItem.objects.filter(order__client=OuterRef("pk"))
            .order_by()
            .values("order__client")
            .annotate(total=Sum(line_cost))
            .values("total")[:1]
        )
        service_cost_total = (
            PurchaseOrderItem.objects.filter(order__sale_order__client=OuterRef("pk"))
            .order_by()
            .values("order__sale_order__client")
            .annotate(total=Sum("amount"))
            .values("total")[:1]
        )

        return (
            User.objects.filter(role=UserRoleChoices.CLIENT)
            .annotate(
                client_name=F("name"),
                client_type=F("revenue_type"),
                revenue=Coalesce(
                    Subquery(invoice_total),
                    Value(Decimal("0.000")),
                    output_field=DecimalField(max_digits=16, decimal_places=3),
                ),
                product_costs=Coalesce(
                    Subquery(product_cost_total),
                    Value(Decimal("0.000")),
                    output_field=DecimalField(max_digits=16, decimal_places=3),
                ),
                service_costs=Coalesce(
                    Subquery(service_cost_total),
                    Value(Decimal("0.000")),
                    output_field=DecimalField(max_digits=16, decimal_places=3),
                ),
                shipping_costs=Value(
                    Decimal("0.000"),
                    output_field=DecimalField(max_digits=16, decimal_places=3),
                ), #todo: add shipping costs to the report
                labor_costs=Value(
                    Decimal("0.000"),
                    output_field=DecimalField(max_digits=16, decimal_places=3),
                ), #todo: add labor costs to the report after taking the decision how labor cost will be calculated and stored in the database
            )
            .annotate(
                gross_profit=ExpressionWrapper(
                    F("revenue")
                    - F("product_costs")
                    - F("service_costs")
                    - F("shipping_costs"),
                    output_field=DecimalField(max_digits=16, decimal_places=3),
                ),
            )
            .annotate(
                net_profit=ExpressionWrapper(
                    F("gross_profit") - F("labor_costs"),
                    output_field=DecimalField(max_digits=16, decimal_places=3),
                ),
                gross_margin_percent=Case(
                    When(revenue=0, then=None),
                    default=ExpressionWrapper(
                        F("gross_profit") * Value(Decimal("100.000")) / F("revenue"),
                        output_field=DecimalField(max_digits=16, decimal_places=3),
                    ),
                    output_field=DecimalField(
                        max_digits=16, decimal_places=3, null=True
                    ),
                ),
                net_margin_percent=Case(
                    When(revenue=0, then=None),
                    default=ExpressionWrapper(
                        F("net_profit") * Value(Decimal("100.000")) / F("revenue"),
                        output_field=DecimalField(max_digits=16, decimal_places=3),
                    ),
                    output_field=DecimalField(
                        max_digits=16, decimal_places=3, null=True
                    ),
                ),
            )
            .values(
                "id",
                "client_name",
                "client_type",
                "revenue",
                "product_costs",
                "service_costs",
                "shipping_costs",
                "labor_costs",
                "gross_profit",
                "net_profit",
                "gross_margin_percent",
                "net_margin_percent",
            )
            .order_by("name")
        )
