"""Business logic for the vertical profitability report."""

from datetime import timedelta
from decimal import Decimal
from typing import TypedDict

from django.db.models import (
    DecimalField,
    DurationField,
    ExpressionWrapper,
    F,
    OuterRef,
    Q,
    QuerySet,
    Subquery,
    Sum,
    Value,
)
from django.db.models.functions import Coalesce

from billing.constants import BillStatusChoices
from billing.models import Invoice
from client.models import OrderItem as ClientOrderItem
from project.models import Project, TimeTracker
from purchase_order.models import OrderItem as PurchaseOrderItem
from user.constants import UserRoleChoices

ZERO = Decimal("0.000")
MONEY = DecimalField(max_digits=16, decimal_places=3)
THREE_PLACES = Decimal("0.001")

DESIGN_ROLES = (
    UserRoleChoices.DESIGN_LEAD,
    UserRoleChoices.JR_DESIGNER,
)
PHOTOGRAPHY_ROLES = (
    UserRoleChoices.PHOTOGRAPHER_LEAD,
    UserRoleChoices.JR_PHOTOGRAPHER,
)


class ProfitabilityValues(TypedDict):
    revenue: Decimal
    product_costs: Decimal
    service_costs: Decimal
    shipping_costs: Decimal
    labor_costs: Decimal
    total_costs: Decimal
    gross_profit: Decimal
    net_profit: Decimal
    gross_margin_percent: Decimal | None
    net_margin_percent: Decimal | None


class ProjectProfitabilityRow(ProfitabilityValues):
    project_id: int
    project_name: str
    vertical: str
    tracked_hours: Decimal


class VerticalProfitabilityRow(ProfitabilityValues):
    vertical: str
    name: str
    tracked_hours: Decimal
    projects: list[ProjectProfitabilityRow]


def _calculate_profitability(
    *,
    revenue: Decimal = ZERO,
    product_costs: Decimal = ZERO,
    service_costs: Decimal = ZERO,
    shipping_costs: Decimal = ZERO,
    labor_costs: Decimal = ZERO,
) -> ProfitabilityValues:
    total_costs = product_costs + service_costs + shipping_costs + labor_costs
    gross_profit = revenue - product_costs - service_costs - shipping_costs
    net_profit = gross_profit - labor_costs

    return {
        "revenue": revenue,
        "product_costs": product_costs,
        "service_costs": service_costs,
        "shipping_costs": shipping_costs,
        "labor_costs": labor_costs,
        "total_costs": total_costs,
        "gross_profit": gross_profit,
        "net_profit": net_profit,
        "gross_margin_percent": (
            gross_profit * Decimal("100") / revenue if revenue else None
        ),
        "net_margin_percent": (
            net_profit * Decimal("100") / revenue if revenue else None
        ),
    }


def _duration_to_hours(duration: timedelta) -> Decimal:
    hours = Decimal(str(duration.total_seconds())) / Decimal("3600")
    return hours.quantize(THREE_PLACES)


def _empty_vertical(vertical: str, name: str) -> VerticalProfitabilityRow:
    return {
        "vertical": vertical,
        "name": name,
        "tracked_hours": ZERO,
        **_calculate_profitability(),
        "projects": [],
    }


def _time_projects(
    vertical: str,
    roles: tuple[UserRoleChoices, ...],
) -> list[ProjectProfitabilityRow]:
    rows = (
        TimeTracker.objects.filter(
            user__role__in=roles,
            task__project__isnull=False,
        )
        .values("task__project_id", "task__project__name")
        .annotate(
            total_duration=Coalesce(
                Sum("total_duration"),
                Value(timedelta(0)),
                output_field=DurationField(),
            )
        )
        .order_by("task__project__name", "task__project_id")
    )

    return [
        {
            "project_id": row["task__project_id"],
            "project_name": row["task__project__name"],
            "vertical": vertical,
            "tracked_hours": _duration_to_hours(row["total_duration"]),
            **_calculate_profitability(),
        }
        for row in rows
    ]


def _invoice_revenue_subquery() -> QuerySet:
    return (
        Invoice.objects.filter(
            project=OuterRef("pk"),
            status__in=[
                BillStatusChoices.APPROVED,
                BillStatusChoices.SENT,
                BillStatusChoices.PAID,
                BillStatusChoices.DEPOSITED,
            ],
        )
        .order_by()
        .values("project")
        .annotate(total=Sum("subtotal"))
        .values("total")[:1]
    )


def _product_cost_subquery() -> QuerySet:
    line_cost = ExpressionWrapper(
        F("product__unit_cost") * F("quantity"),
        output_field=MONEY,
    )
    return (
        ClientOrderItem.objects.filter(order__project=OuterRef("pk"))
        .order_by()
        .values("order__project")
        .annotate(total=Sum(line_cost))
        .values("total")[:1]
    )


def _service_cost_subquery() -> QuerySet:
    return (
        PurchaseOrderItem.objects.filter(order__sale_order__project=OuterRef("pk"))
        .order_by()
        .values("order__sale_order__project")
        .annotate(total=Sum("amount"))
        .values("total")[:1]
    )


def _production_projects() -> list[ProjectProfitabilityRow]:
    rows = (
        Project.objects.annotate(
            revenue=Coalesce(
                Subquery(_invoice_revenue_subquery()),
                Value(ZERO),
                output_field=MONEY,
            ),
            product_costs=Coalesce(
                Subquery(_product_cost_subquery()),
                Value(ZERO),
                output_field=MONEY,
            ),
            service_costs=Coalesce(
                Subquery(_service_cost_subquery()),
                Value(ZERO),
                output_field=MONEY,
            ),
        )
        .filter(
            Q(revenue__gt=ZERO) | Q(product_costs__gt=ZERO) | Q(service_costs__gt=ZERO)
        )
        .values("id", "name", "revenue", "product_costs", "service_costs")
        .order_by("name", "id")
    )

    return [
        {
            "project_id": row["id"],
            "project_name": row["name"],
            "vertical": "production",
            "tracked_hours": ZERO,
            **_calculate_profitability(
                revenue=row["revenue"],
                product_costs=row["product_costs"],
                service_costs=row["service_costs"],
            ),
        }
        for row in rows
    ]


def _summarize_vertical(
    vertical: str,
    name: str,
    projects: list[ProjectProfitabilityRow],
) -> VerticalProfitabilityRow:
    result = _empty_vertical(vertical, name)
    result["projects"] = projects
    result["tracked_hours"] = sum(
        (project["tracked_hours"] for project in projects),
        ZERO,
    )

    money_fields = (
        "revenue",
        "product_costs",
        "service_costs",
        "shipping_costs",
        "labor_costs",
    )
    totals = {
        field: sum((project[field] for project in projects), ZERO)
        for field in money_fields
    }
    result.update(_calculate_profitability(**totals))
    return result


def build_vertical_profitability_report() -> list[VerticalProfitabilityRow]:
    """Build the five vertical rows in their display order."""
    return [
        _summarize_vertical(
            "design",
            "Design",
            _time_projects("design", DESIGN_ROLES),
        ),
        _summarize_vertical(
            "production",
            "Production/Merch",
            _production_projects(),
        ),
        _empty_vertical("social", "Social"),
        _summarize_vertical(
            "photography",
            "Photography",
            _time_projects("photography", PHOTOGRAPHY_ROLES),
        ),
        _empty_vertical("architecture", "Architecture"),
    ]
