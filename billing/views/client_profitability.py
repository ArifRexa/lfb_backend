"""Client profitability report API views."""

from decimal import Decimal

from django.db.models import (
    DecimalField,
    ExpressionWrapper,
    F,
    OuterRef,
    Subquery,
    Sum,
    Value,
)
from django.db.models.functions import Coalesce

from app.utils.views import BaseModelViewSet
from billing.constants import BillStatusChoices
from billing.models import Invoice
from billing.serializers import ClientProfitabilityReportSerializer
from client.models import OrderItem as ClientOrderItem
from purchase_order.models import OrderItem as PurchaseOrderItem
from user.constants import UserRoleChoices
from user.models import User


class ClientProfitabilityReportViewSet(BaseModelViewSet):
    """Basic per-client profitability report."""

    serializer_class = ClientProfitabilityReportSerializer
    http_method_names = ["get", "head", "options"]
    ordering_fields = [
        "name",
        "revenue_type",
        "revenue",
        "product_costs",
        "service_costs",
    ]
    ordering = ["name"]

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
            )
            .order_by("name")
        )
