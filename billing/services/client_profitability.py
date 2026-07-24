"""Client profitability report aggregation.

Revenue is recognized from issued invoices in the requested period. Costs use
their own operational dates so the report behaves like a period P&L:

* product cost: customer-order date (falling back to its creation date)
* service and inbound freight: purchase-order date
* outbound freight: shipment order date (falling back to its creation date)

The aggregation intentionally uses separate queries for each source. Joining
all sources onto clients in one queryset would multiply invoice and cost rows.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal
from typing import Any, Iterable

from django.db.models import DateField, Prefetch, Q, QuerySet
from django.db.models.functions import Cast, Coalesce

from billing.constants import BillStatusChoices
from billing.models import Invoice
from client.constants import (
    ClientBillingTypeChoices,
    ClientRevenueTypeChoices,
)
from client.constants import (
    OrderStatusChoices as CustomerOrderStatusChoices,
)
from client.models import ClientMembership, Shipment
from client.models import OrderItem as CustomerOrderItem
from project.constants import ProjectStatusChoices
from project.models import Project
from project.models.task import Task
from purchase_order.constants import OrderStatusChoices as PurchaseOrderStatusChoices
from purchase_order.models import Order as PurchaseOrder
from purchase_order.models import OrderItem as PurchaseOrderItem
from purchase_order.models import OrderVendorService
from user.constants import UserRoleChoices
from user.models import User

ZERO = Decimal("0.000")
MONEY_QUANTUM = Decimal("0.001")
PERCENT = Decimal("0.01")

REVENUE_STATUSES = (
    BillStatusChoices.APPROVED,
    BillStatusChoices.SENT,
    BillStatusChoices.PAID,
    BillStatusChoices.DEPOSITED,
)
OUTSTANDING_REVENUE_STATUSES = (
    BillStatusChoices.APPROVED,
    BillStatusChoices.SENT,
)
PAID_REVENUE_STATUSES = (
    BillStatusChoices.PAID,
    BillStatusChoices.DEPOSITED,
)

METRIC_AMOUNT_FIELDS = (
    "cash_revenue",
    "trade_value",
    "revenue",
    "paid_invoice_value",
    "outstanding_invoice_value",
    "product_costs",
    "service_costs",
    "shipping_costs",
    "labor_costs",
)


def money(value: Any) -> Decimal:
    if value is None:
        return ZERO
    if not isinstance(value, Decimal):
        value = Decimal(str(value))
    return value.quantize(MONEY_QUANTUM, rounding=ROUND_HALF_UP)


def margin_percent(profit: Decimal, revenue: Decimal) -> Decimal | None:
    if revenue == 0:
        return None
    return ((profit / revenue) * Decimal("100")).quantize(
        PERCENT,
        rounding=ROUND_HALF_UP,
    )


def margin_band(
    percentage: Decimal | None,
    *,
    profit: Decimal,
) -> str:
    if percentage is None:
        return "red" if profit < 0 else "not_applicable"
    if percentage > Decimal("30"):
        return "green"
    if percentage >= Decimal("15"):
        return "yellow"
    return "red"


def new_metrics() -> dict[str, Any]:
    return {
        **{field: ZERO for field in METRIC_AMOUNT_FIELDS},
        "invoice_ids": set(),
        "missing_unit_cost_product_ids": set(),
        "missing_unit_cost_line_count": 0,
    }


def add_metrics(target: dict[str, Any], source: dict[str, Any]) -> None:
    for field in METRIC_AMOUNT_FIELDS:
        target[field] += money(source.get(field))
    target["invoice_ids"].update(source.get("invoice_ids") or set())
    target["missing_unit_cost_product_ids"].update(
        source.get("missing_unit_cost_product_ids") or set()
    )
    target["missing_unit_cost_line_count"] += int(
        source.get("missing_unit_cost_line_count") or 0
    )


def finalize_metrics(metrics: dict[str, Any]) -> dict[str, Any]:
    values = {field: money(metrics.get(field)) for field in METRIC_AMOUNT_FIELDS}

    # TODO(PROFITABILITY): calculate tracked hours * internal labor cost rate.
    # Labor remains zero until LFB enables the internal-cost configuration.
    values["labor_costs"] = ZERO

    gross_profit = money(
        values["revenue"]
        - values["product_costs"]
        - values["service_costs"]
        - values["shipping_costs"]
    )
    net_profit = money(gross_profit - values["labor_costs"])
    gross_margin = margin_percent(gross_profit, values["revenue"])
    net_margin = margin_percent(net_profit, values["revenue"])

    missing_product_count = len(metrics.get("missing_unit_cost_product_ids") or set())
    missing_line_count = int(metrics.get("missing_unit_cost_line_count") or 0)
    warnings = []
    if missing_product_count:
        noun = "product has" if missing_product_count == 1 else "products have"
        warnings.append(
            {
                "code": "product_cost_incomplete",
                "count": missing_product_count,
                "line_count": missing_line_count,
                "message": (
                    "Cost data incomplete — "
                    f"{missing_product_count} {noun} no unit_cost. "
                    "Margin may be overstated."
                ),
            }
        )
    warnings.append(
        {
            "code": "labor_cost_not_calculated",
            "message": (
                "Labor costs are not calculated yet and are reported as $0.00."
            ),
        }
    )

    return {
        **values,
        "total_costs": money(
            values["product_costs"]
            + values["service_costs"]
            + values["shipping_costs"]
            + values["labor_costs"]
        ),
        "gross_profit": gross_profit,
        "net_profit": net_profit,
        "gross_margin_percent": gross_margin,
        "net_margin_percent": net_margin,
        "gross_margin_band": margin_band(gross_margin, profit=gross_profit),
        "net_margin_band": margin_band(net_margin, profit=net_profit),
        "invoice_count": len(metrics.get("invoice_ids") or set()),
        "missing_unit_cost_product_count": missing_product_count,
        "missing_unit_cost_line_count": missing_line_count,
        "labor_cost_status": "not_calculated",
        "warnings": warnings,
    }


def allocate_amount(
    amount: Decimal,
    targets: Iterable[tuple[Any, Decimal]],
) -> list[tuple[Any, Decimal]]:
    """Allocate an amount by largest remainder, preserving its exact money-quantum total."""

    amount = money(amount)
    target_list = list(targets)
    if not target_list:
        return []
    if len(target_list) == 1:
        return [(target_list[0][0], amount)]

    total_weight = sum(
        (max(money(weight), ZERO) for _target, weight in target_list),
        ZERO,
    )
    if total_weight == 0:
        target_list = [(target, Decimal("1")) for target, _weight in target_list]
        total_weight = Decimal(len(target_list))

    sign = Decimal("-1") if amount < 0 else Decimal("1")
    total_units = int((abs(amount) / MONEY_QUANTUM).to_integral_value())
    bases: list[int] = []
    remainders: list[tuple[Decimal, int]] = []
    for index, (_target, weight) in enumerate(target_list):
        exact_units = Decimal(total_units) * max(money(weight), ZERO) / total_weight
        base_units = int(exact_units.to_integral_value(rounding=ROUND_DOWN))
        bases.append(base_units)
        remainders.append((exact_units - Decimal(base_units), index))

    units_remaining = total_units - sum(bases)
    for _remainder, index in sorted(
        remainders,
        key=lambda item: (-item[0], item[1]),
    )[:units_remaining]:
        bases[index] += 1

    return [
        (
            target,
            ZERO if base_units == 0 else money(sign * Decimal(base_units) * MONEY_QUANTUM),
        )
        for (target, _weight), base_units in zip(target_list, bases, strict=True)
    ]


@dataclass
class ProfitabilityReportResult:
    period: dict[str, Any]
    rows: list[dict[str, Any]]
    projects_by_client: dict[int, list[dict[str, Any]]]
    portfolio_totals: dict[str, dict[str, Any]]
    warnings: list[dict[str, Any]]


class ClientProfitabilityReportService:
    """Build the client summary and its reconciling project drill-down."""

    def __init__(
        self,
        *,
        date_from: date | None = None,
        date_to: date | None = None,
        client_id: int | None = None,
        included_revenue_types: Iterable[str] | None = None,
    ) -> None:
        self.date_from = date_from
        self.date_to = date_to
        self.client_id = client_id
        self.included_revenue_types = set(
            included_revenue_types or ClientRevenueTypeChoices.values
        )
        self.clients: dict[int, dict[str, Any]] = {}
        self.client_owner_ids: dict[int, int] = {}
        self.ambiguous_member_owner_ids: dict[int, set[int]] = {}
        self.source_client_ids: set[int] = set()
        self.projects: dict[int, dict[str, Any]] = {}
        self.retainer_projects: dict[int, list[int]] = defaultdict(list)
        self.report_warnings: list[dict[str, Any]] = []
        self.unattributed: dict[str, Any] = {
            "product_line_count": 0,
            "service_line_count": 0,
            "shipment_count": 0,
            "purchase_order_shipping_count": 0,
            "purchase_order_shipping_amount": ZERO,
        }

    def build(self) -> ProfitabilityReportResult:
        self._load_clients_and_projects()
        self._add_invoice_revenue()
        self._add_product_costs()
        self._add_service_costs()
        self._add_shipment_costs()
        self._add_purchase_order_shipping_costs()
        return self._finalize()

    def build_revenue_only(self) -> ProfitabilityReportResult:
        """Build the same reconciled invoice allocation without cost queries.

        Operational reports such as team utilization need the profitability
        report's established invoice/project allocation rules, but do not need
        product, service, freight, or labor-cost aggregation.
        """

        self._load_clients_and_projects()
        self._add_invoice_revenue()
        return self._finalize()

    def normalized_client_id(self, client_id: int | None) -> int | None:
        """Return the canonical client owner after report clients are loaded."""

        return self._normalized_client_id(client_id)

    def _load_clients_and_projects(self) -> None:
        all_clients = list(
            User.objects.filter(role=UserRoleChoices.CLIENT)
            .filter(
                Q(client_profile__isnull=False) | Q(client_memberships__isnull=True)
            )
            .select_related("company")
            .distinct()
        )

        owner_ids = {client.id for client in all_clients}
        for client in all_clients:
            self.client_owner_ids[client.id] = client.id
            if self.client_id is not None and client.id != self.client_id:
                continue
            self.clients[client.id] = {
                "client_id": client.id,
                "client_name": client.name,
                "company_name": client.company.name if client.company_id else "",
                "billing_type": client.billing_type,
                "revenue_type": (client.revenue_type or ClientRevenueTypeChoices.CASH),
                "metrics": new_metrics(),
                "projects": {},
                "revenue_types_seen": set(),
            }

        member_owner_ids: dict[int, set[int]] = defaultdict(set)
        memberships = ClientMembership.objects.filter(
            client__user_id__in=owner_ids,
            is_active=True,
        ).values_list("user_id", "client__user_id")
        for user_id, owner_id in memberships:
            if user_id not in owner_ids:
                member_owner_ids[user_id].add(owner_id)
        for user_id, membership_owner_ids in member_owner_ids.items():
            if len(membership_owner_ids) == 1:
                self.client_owner_ids[user_id] = next(iter(membership_owner_ids))
            elif membership_owner_ids.intersection(self.clients):
                self.ambiguous_member_owner_ids[user_id] = membership_owner_ids
        self.source_client_ids = {
            user_id
            for user_id, owner_id in self.client_owner_ids.items()
            if owner_id in self.clients
        }

        if not self.clients:
            return

        projects = Project._base_manager.filter(
            client_id__in=self.client_owner_ids
        ).values(
            "id",
            "client_id",
            "name",
            "code",
            "billing_type",
            "revenue_type",
            "is_active",
            "parent_id",
            "status",
        )
        for project in projects:
            owner_id = self._normalized_client_id(project["client_id"])
            project["client_id"] = owner_id
            self.projects[project["id"]] = project
            if (
                owner_id in self.clients
                and project["is_active"]
                and project["parent_id"] is None
                and project["status"] != ProjectStatusChoices.ARCHIVED
                and project["billing_type"] == ClientBillingTypeChoices.RETAINER
            ):
                self.retainer_projects[project["client_id"]].append(project["id"])

    def _normalized_client_id(self, client_id: int | None) -> int | None:
        if client_id is None:
            return None
        return self.client_owner_ids.get(client_id, client_id)

    def _with_date_range(self, queryset: QuerySet, field_name: str) -> QuerySet:
        if self.date_from is not None:
            queryset = queryset.filter(**{f"{field_name}__gte": self.date_from})
        if self.date_to is not None:
            queryset = queryset.filter(**{f"{field_name}__lte": self.date_to})
        return queryset

    def _effective_revenue_type(
        self,
        client_id: int,
        project_id: int | None,
    ) -> str:
        project = self.projects.get(project_id) if project_id is not None else None
        if project and project.get("client_id") != client_id:
            project = None
        if project and project.get("revenue_type"):
            return project["revenue_type"]
        client = self.clients.get(client_id) or {}
        return client.get("revenue_type") or ClientRevenueTypeChoices.CASH

    def _project_state(
        self,
        client_id: int,
        project_id: int | None,
    ) -> dict[str, Any] | None:
        client = self.clients.get(client_id)
        if client is None:
            return None
        project = self.projects.get(project_id) if project_id is not None else None
        if project_id is not None and (
            project is None or project.get("client_id") != client_id
        ):
            project_id = None
            project = None
        states = client["projects"]
        if project_id not in states:
            revenue_type = self._effective_revenue_type(client_id, project_id)
            states[project_id] = {
                "project_id": project_id,
                "project_code": project.get("code") if project else None,
                "project_name": project.get("name") if project else "Unattributed",
                "billing_type": (
                    project.get("billing_type") if project else client["billing_type"]
                ),
                "revenue_type": revenue_type,
                "metrics": new_metrics(),
            }
        return states[project_id]

    def _canonical_target(
        self,
        client_id: int | None,
        project_id: int | None,
    ) -> tuple[int, int | None] | None:
        """Return an ownership-safe target inside the selected report scope."""

        target = self._global_target(client_id, project_id)
        expected_owner_id = self._normalized_client_id(client_id)
        if (
            target is None
            or target[0] != expected_owner_id
            or target[0] not in self.clients
        ):
            return None
        return target

    def _global_target(
        self,
        client_id: int | None,
        project_id: int | None,
    ) -> tuple[int, int | None] | None:
        """Resolve ownership independently of any client filter on the report."""

        owner_id = self._normalized_client_id(client_id)
        if project_id is not None:
            project = self.projects.get(project_id)
            if project is None:
                return None
            owner_id = project.get("client_id")
        if owner_id is None:
            return None
        return owner_id, project_id

    def _first_report_target(
        self,
        candidates: Iterable[tuple[int | None, int | None]],
    ) -> tuple[int, int | None] | None:
        candidate_list = list(candidates)
        ordered_candidates = [
            *(candidate for candidate in candidate_list if candidate[1] is not None),
            *(candidate for candidate in candidate_list if candidate[1] is None),
        ]
        for client_id, project_id in ordered_candidates:
            target = self._global_target(client_id, project_id)
            if target is not None:
                return target
        return None

    @staticmethod
    def _customer_order_project(customer_order: Any) -> Any:
        if customer_order is None:
            return None
        if customer_order.project_id:
            return customer_order.project
        if (
            customer_order.task_id
            and customer_order.task
            and customer_order.task.project_id
        ):
            return customer_order.task.project
        return None

    def _clean_purchase_targets(
        self,
        targets: Iterable[tuple[int | None, int | None]],
    ) -> list[tuple[int, int | None]]:
        cleaned = {
            target
            for client_id, project_id in targets
            if (target := self._global_target(client_id, project_id)) is not None
        }
        clients_with_projects = {
            client_id for client_id, project_id in cleaned if project_id is not None
        }
        cleaned = {
            (client_id, project_id)
            for client_id, project_id in cleaned
            if project_id is not None or client_id not in clients_with_projects
        }
        return sorted(cleaned, key=lambda target: (target[0], target[1] or 0))

    def _revenue_type_is_included(
        self,
        client_id: int,
        project_id: int | None,
    ) -> bool:
        return (
            self._effective_revenue_type(client_id, project_id)
            in self.included_revenue_types
        )

    def _add_amount(
        self,
        *,
        client_id: int | None,
        project_id: int | None,
        field: str,
        amount: Any,
    ) -> bool:
        client_id = self._normalized_client_id(client_id)
        if client_id is None or client_id not in self.clients:
            return False
        if not self._revenue_type_is_included(client_id, project_id):
            return True
        amount = money(amount)
        client = self.clients[client_id]
        project_state = self._project_state(client_id, project_id)
        if project_state is None:
            return False
        client["metrics"][field] += amount
        project_state["metrics"][field] += amount
        client["revenue_types_seen"].add(project_state["revenue_type"])
        return True

    def _add_invoice(
        self,
        *,
        client_id: int,
        project_id: int | None,
        invoice_id: int,
        status: str,
        amount: Decimal,
    ) -> None:
        client_id = self._normalized_client_id(client_id)
        if client_id is None or client_id not in self.clients:
            return
        if not self._revenue_type_is_included(client_id, project_id):
            return
        project_state = self._project_state(client_id, project_id)
        if project_state is None:
            return
        revenue_type = project_state["revenue_type"]

        self._add_amount(
            client_id=client_id,
            project_id=project_id,
            field="revenue",
            amount=(
                ZERO if revenue_type == ClientRevenueTypeChoices.PRO_BONO else amount
            ),
        )
        if revenue_type == ClientRevenueTypeChoices.BARTER:
            self._add_amount(
                client_id=client_id,
                project_id=project_id,
                field="trade_value",
                amount=amount,
            )
        elif revenue_type != ClientRevenueTypeChoices.PRO_BONO:
            self._add_amount(
                client_id=client_id,
                project_id=project_id,
                field="cash_revenue",
                amount=amount,
            )

        status_field = (
            "paid_invoice_value"
            if status in PAID_REVENUE_STATUSES
            else "outstanding_invoice_value"
        )
        self._add_amount(
            client_id=client_id,
            project_id=project_id,
            field=status_field,
            amount=amount,
        )
        self.clients[client_id]["metrics"]["invoice_ids"].add(invoice_id)
        project_state["metrics"]["invoice_ids"].add(invoice_id)

    def _invoice_allocations(
        self, invoice: Invoice
    ) -> list[tuple[int | None, Decimal]]:
        owner_id = self._normalized_client_id(invoice.client_id)

        if invoice.project_id and self._canonical_target(owner_id, invoice.project_id):
            return [(invoice.project_id, money(invoice.total_amount))]
        invoice_order_project = self._customer_order_project(
            invoice.order if invoice.order_id else None
        )
        if invoice_order_project and self._canonical_target(
            owner_id, invoice_order_project.id
        ):
            return [(invoice_order_project.id, money(invoice.total_amount))]

        weights: dict[int | None, Decimal] = defaultdict(Decimal)

        def add_weight(project_id: int | None, amount: Any) -> None:
            target = (
                self._canonical_target(owner_id, project_id)
                if project_id is not None
                else None
            )
            weights[target[1] if target is not None else None] += money(amount)

        for line in invoice.customer_order_lines.all():
            if not line.is_active:
                continue
            project = self._customer_order_project(line.customer_order)
            add_weight(project.id if project else None, line.amount)
        product_lines = [line for line in invoice.product_lines.all() if line.is_active]
        grouped_parent_ids = {
            line.parent_id for line in product_lines if line.parent_id is not None
        }
        for line in product_lines:
            if not line.is_active:
                continue
            if line.id in grouped_parent_ids:
                continue
            if line.ref_co_item_id and line.ref_co_item:
                project = self._customer_order_project(line.ref_co_item.order)
                add_weight(project.id if project else None, line.amount)
            else:
                add_weight(None, line.amount)
        for line in invoice.task_lines.all():
            if not line.is_active:
                continue
            if line.task_id and line.task:
                add_weight(line.task.project_id, line.amount)
            else:
                add_weight(None, line.amount)
        for line in invoice.project_tracker_lines.all():
            if not line.is_active:
                continue
            add_weight(line.project_id, line.amount)
        for line in invoice.additional_fee_lines.all():
            if not line.is_active:
                continue
            if (
                line.ref_project_additional_service_id
                and line.ref_project_additional_service
            ):
                add_weight(
                    line.ref_project_additional_service.project_id,
                    line.amount,
                )
            else:
                add_weight(None, line.amount)
        for line in invoice.vendor_service_lines.all():
            if not line.is_active:
                continue
            if line.ref_po_vendor_service_id and line.ref_po_vendor_service:
                add_weight(line.ref_po_vendor_service.project_id, line.amount)
            else:
                add_weight(None, line.amount)
        for line in invoice.purchase_order_lines.all():
            if not line.is_active:
                continue
            targets = self._invoice_purchase_order_line_targets(line)
            if not targets:
                add_weight(None, line.amount)
                continue
            for (_client_id, project_id), allocated_amount in allocate_amount(
                line.amount,
                ((target, Decimal("1")) for target in targets),
            ):
                add_weight(project_id, allocated_amount)
        for line in invoice.shipment_lines.all():
            if not line.is_active:
                continue
            shipment = line.shipment
            project = self._customer_order_project(
                shipment.order if shipment.order_id else None
            )
            project_id = project.id if project else None
            if project_id is None and shipment.task_id and shipment.task:
                project_id = shipment.task.project_id
            add_weight(project_id, line.amount)

        if weights and any(project_id is not None for project_id in weights):
            return allocate_amount(
                money(invoice.total_amount),
                weights.items(),
            )

        client = self.clients.get(owner_id) or {}
        retainer_project_ids = self.retainer_projects.get(owner_id, [])
        if (
            client.get("billing_type") == ClientBillingTypeChoices.RETAINER
            and len(retainer_project_ids) == 1
        ):
            return [(retainer_project_ids[0], money(invoice.total_amount))]
        if weights:
            return allocate_amount(
                money(invoice.total_amount),
                weights.items(),
            )
        return [(None, money(invoice.total_amount))]

    def _add_invoice_revenue(self) -> None:
        if not self.clients:
            return
        invoices = (
            Invoice.objects.filter(
                client_id__in=self.source_client_ids,
                status__in=REVENUE_STATUSES,
                is_active=True,
            )
            .select_related("order__project", "order__task__project", "project")
            .prefetch_related(
                "customer_order_lines__customer_order__project",
                "customer_order_lines__customer_order__task__project",
                "product_lines__ref_co_item__order__project",
                "product_lines__ref_co_item__order__task__project",
                "task_lines__task__project",
                "project_tracker_lines__project",
                "additional_fee_lines__ref_project_additional_service__project",
                "vendor_service_lines__ref_po_vendor_service__project",
                "purchase_order_lines__purchase_order__sale_order__project",
                "purchase_order_lines__purchase_order__sale_order__task__project",
                "purchase_order_lines__purchase_order__task__project",
                "purchase_order_lines__purchase_order__tasks__customer_order__project",
                "purchase_order_lines__purchase_order__tasks__customer_order__task__project",
                "purchase_order_lines__purchase_order__tasks__project",
                "purchase_order_lines__purchase_order__items__client_order_item__order__project",
                "purchase_order_lines__purchase_order__items__client_order_item__order__task__project",
                "purchase_order_lines__purchase_order__vendor_services__project",
                "purchase_order_lines__items__client_order_item__order__project",
                "purchase_order_lines__items__client_order_item__order__task__project",
                "purchase_order_lines__services__project",
                "shipment_lines__shipment__order__project",
                "shipment_lines__shipment__order__task__project",
                "shipment_lines__shipment__task__project",
            )
        )
        invoices = self._with_date_range(invoices, "bill_date")
        for invoice in invoices:
            for project_id, allocated_amount in self._invoice_allocations(invoice):
                self._add_invoice(
                    client_id=self._normalized_client_id(invoice.client_id),
                    project_id=project_id,
                    invoice_id=invoice.id,
                    status=invoice.status,
                    amount=allocated_amount,
                )

    def _effective_customer_order_date(self, queryset: QuerySet) -> QuerySet:
        return queryset.annotate(
            profitability_date=Coalesce(
                "order__order_date",
                Cast("order__created_at", output_field=DateField()),
                output_field=DateField(),
            )
        )

    def _add_product_costs(self) -> None:
        if not self.clients:
            return
        items = (
            CustomerOrderItem.objects.filter(is_active=True, order__is_active=True)
            .filter(
                Q(order__client_id__in=self.source_client_ids)
                | Q(order__project__client_id__in=self.source_client_ids)
                | Q(order__task__project__client_id__in=self.source_client_ids)
            )
            .exclude(order__status=CustomerOrderStatusChoices.CANCELLED)
            .exclude(status=CustomerOrderStatusChoices.CANCELLED)
            .select_related("order__project", "order__task__project", "product")
        )
        items = self._effective_customer_order_date(items)
        items = self._with_date_range(items, "profitability_date")

        for item in items:
            project_id = item.order.project_id
            project_client_id = (
                item.order.project.client_id if item.order.project_id else None
            )
            task_project_id = (
                item.order.task.project_id
                if item.order.task_id and item.order.task
                else None
            )
            task_client_id = (
                item.order.task.project.client_id
                if task_project_id and item.order.task.project
                else None
            )
            target = self._first_report_target(
                (
                    (project_client_id, project_id),
                    (task_client_id, task_project_id),
                    (item.order.client_id, None),
                )
            )
            if target is None:
                self.unattributed["product_line_count"] += 1
                continue
            client_id, project_id = target
            if client_id not in self.clients:
                continue
            if not self._revenue_type_is_included(
                client_id,
                project_id,
            ):
                continue

            if item.product.unit_cost is None:
                project_state = self._project_state(client_id, project_id)
                if project_state is None:
                    self.unattributed["product_line_count"] += 1
                    continue
                for metrics in (
                    self.clients[client_id]["metrics"],
                    project_state["metrics"],
                ):
                    metrics["missing_unit_cost_product_ids"].add(item.product_id)
                    metrics["missing_unit_cost_line_count"] += 1
                self.clients[client_id]["revenue_types_seen"].add(
                    project_state["revenue_type"]
                )
                continue

            if not self._add_amount(
                client_id=client_id,
                project_id=project_id,
                field="product_costs",
                amount=money(item.product.unit_cost) * item.quantity,
            ):
                self.unattributed["product_line_count"] += 1

    def _add_service_costs(self) -> None:
        if not self.clients:
            return
        services = (
            OrderVendorService.objects.filter(is_active=True, order__is_active=True)
            .filter(
                Q(project__client_id__in=self.source_client_ids)
                | Q(customer_order__client_id__in=self.source_client_ids)
                | Q(customer_order__project__client_id__in=self.source_client_ids)
                | Q(customer_order__task__project__client_id__in=self.source_client_ids)
                | Q(client_order_item__order__client_id__in=self.source_client_ids)
                | Q(
                    client_order_item__order__project__client_id__in=(
                        self.source_client_ids
                    )
                )
                | Q(
                    client_order_item__order__task__project__client_id__in=(
                        self.source_client_ids
                    )
                )
            )
            .exclude(order__status=PurchaseOrderStatusChoices.CANCELED)
            .select_related(
                "project",
                "customer_order__project",
                "customer_order__task__project",
                "client_order_item__order__project",
                "client_order_item__order__task__project",
            )
        )
        services = self._with_date_range(services, "order__order_date")
        for service in services:
            customer_order = (
                service.customer_order if service.customer_order_id else None
            )
            item_order = (
                service.client_order_item.order
                if service.client_order_item_id
                else None
            )
            customer_order_project = self._customer_order_project(customer_order)
            item_order_project = self._customer_order_project(item_order)
            target = self._first_report_target(
                (
                    (service.project.client_id, service.project_id),
                    (
                        customer_order_project.client_id
                        if customer_order_project
                        else None,
                        customer_order_project.id if customer_order_project else None,
                    ),
                    (
                        customer_order.client_id if customer_order else None,
                        customer_order.project_id if customer_order else None,
                    ),
                    (
                        item_order_project.client_id if item_order_project else None,
                        item_order_project.id if item_order_project else None,
                    ),
                    (
                        item_order.client_id if item_order else None,
                        item_order.project_id if item_order else None,
                    ),
                )
            )
            client_id, project_id = target or (None, None)
            if target is not None and client_id not in self.clients:
                continue
            if not self._add_amount(
                client_id=client_id,
                project_id=project_id,
                field="service_costs",
                amount=service.amount,
            ):
                self.unattributed["service_line_count"] += 1

    def _effective_shipment_date(self, queryset: QuerySet) -> QuerySet:
        return queryset.annotate(
            profitability_date=Coalesce(
                "order_date",
                Cast("created_at", output_field=DateField()),
                output_field=DateField(),
            )
        )

    def _add_shipment_costs(self) -> None:
        if not self.clients:
            return
        shipments = Shipment.objects.filter(is_active=True).filter(
            Q(client_id__in=self.source_client_ids)
            | Q(order__client_id__in=self.source_client_ids)
            | Q(order__project__client_id__in=self.source_client_ids)
            | Q(order__task__project__client_id__in=self.source_client_ids)
            | Q(task__project__client_id__in=self.source_client_ids)
        )
        shipments = shipments.select_related(
            "client",
            "order__client",
            "order__project",
            "order__task__project",
            "task__project",
        )
        shipments = self._effective_shipment_date(shipments)
        shipments = self._with_date_range(shipments, "profitability_date")
        for shipment in shipments:
            customer_order = shipment.order if shipment.order_id else None
            task = shipment.task if shipment.task_id else None
            customer_order_project = self._customer_order_project(customer_order)
            target = self._first_report_target(
                (
                    (
                        customer_order_project.client_id
                        if customer_order_project
                        else None,
                        customer_order_project.id if customer_order_project else None,
                    ),
                    (
                        task.project.client_id if task and task.project_id else None,
                        task.project_id if task else None,
                    ),
                    (
                        customer_order.client_id if customer_order else None,
                        customer_order.project_id if customer_order else None,
                    ),
                    (shipment.client_id, None),
                )
            )
            client_id, project_id = target or (None, None)
            if target is not None and client_id not in self.clients:
                continue
            if not self._add_amount(
                client_id=client_id,
                project_id=project_id,
                field="shipping_costs",
                amount=shipment.shipping_amount,
            ):
                self.unattributed["shipment_count"] += 1

    def _purchase_order_targets(
        self,
        purchase_order: PurchaseOrder,
    ) -> list[tuple[int, int | None]]:
        targets: set[tuple[int | None, int | None]] = set()

        def add_target(client_id: int | None, project_id: int | None) -> None:
            targets.add((client_id, project_id))

        if purchase_order.sale_order_id and purchase_order.sale_order:
            sale_order = purchase_order.sale_order
            project = self._customer_order_project(sale_order)
            add_target(
                project.client_id if project else sale_order.client_id,
                project.id if project else None,
            )
        if purchase_order.task_id and purchase_order.task:
            project = purchase_order.task.project
            if project and project.client_id is not None:
                add_target(project.client_id, project.id)

        for task in purchase_order.tasks.all():
            if not task.is_active:
                continue
            if task.customer_order_id and task.customer_order:
                customer_order = task.customer_order
                project = self._customer_order_project(customer_order)
                project = project or (task.project if task.project_id else None)
                add_target(
                    project.client_id if project else customer_order.client_id,
                    project.id if project else None,
                )
            elif task.project_id and task.project:
                add_target(task.project.client_id, task.project_id)
        for item in purchase_order.items.all():
            if not item.is_active:
                continue
            customer_order = item.client_order_item.order
            project = self._customer_order_project(customer_order)
            add_target(
                project.client_id
                if project
                else (item.client_id or customer_order.client_id),
                project.id if project else None,
            )
        for service in purchase_order.vendor_services.all():
            if not service.is_active:
                continue
            add_target(service.project.client_id, service.project_id)
        return self._clean_purchase_targets(targets)

    def _invoice_purchase_order_line_targets(
        self,
        line: Any,
    ) -> list[tuple[int, int | None]]:
        targets: set[tuple[int | None, int | None]] = set()
        for item in line.items.all():
            if not item.is_active:
                continue
            customer_order = item.client_order_item.order
            project = self._customer_order_project(customer_order)
            targets.add(
                (
                    project.client_id
                    if project
                    else (item.client_id or customer_order.client_id),
                    project.id if project else None,
                )
            )
        for service in line.services.all():
            if service.is_active:
                targets.add((service.project.client_id, service.project_id))
        return self._clean_purchase_targets(targets) or self._purchase_order_targets(
            line.purchase_order
        )

    def _add_purchase_order_shipping_costs(self) -> None:
        if not self.clients:
            return
        po_items = PurchaseOrderItem.objects.filter(is_active=True).select_related(
            "client",
            "client_order_item__order__project",
            "client_order_item__order__task__project",
        )
        po_services = OrderVendorService.objects.filter(is_active=True).select_related(
            "project"
        )
        reverse_tasks = Task._base_manager.filter(is_active=True).select_related(
            "project",
            "customer_order__project",
            "customer_order__task__project",
        )
        purchase_orders = (
            PurchaseOrder.objects.filter(is_active=True)
            .exclude(status=PurchaseOrderStatusChoices.CANCELED)
            .exclude(shipping_cost=0)
            .filter(
                Q(sale_order__client_id__in=self.source_client_ids)
                | Q(sale_order__project__client_id__in=self.source_client_ids)
                | Q(sale_order__task__project__client_id__in=self.source_client_ids)
                | Q(task__project__client_id__in=self.source_client_ids)
                | Q(tasks__customer_order__client_id__in=self.source_client_ids)
                | Q(
                    tasks__customer_order__project__client_id__in=(
                        self.source_client_ids
                    )
                )
                | Q(
                    tasks__customer_order__task__project__client_id__in=(
                        self.source_client_ids
                    )
                )
                | Q(tasks__project__client_id__in=self.source_client_ids)
                | Q(items__client_id__in=self.source_client_ids)
                | Q(
                    items__client_order_item__order__client_id__in=(
                        self.source_client_ids
                    )
                )
                | Q(
                    items__client_order_item__order__project__client_id__in=(
                        self.source_client_ids
                    )
                )
                | Q(
                    items__client_order_item__order__task__project__client_id__in=(
                        self.source_client_ids
                    )
                )
                | Q(vendor_services__project__client_id__in=self.source_client_ids)
            )
            .distinct()
            .select_related(
                "sale_order__client",
                "sale_order__project",
                "sale_order__task__project",
                "task__project",
            )
            .prefetch_related(
                Prefetch("items", queryset=po_items),
                Prefetch("vendor_services", queryset=po_services),
                Prefetch("tasks", queryset=reverse_tasks),
            )
        )
        purchase_orders = self._with_date_range(purchase_orders, "order_date")
        for purchase_order in purchase_orders:
            shipping_cost = money(purchase_order.shipping_cost)
            if shipping_cost == 0:
                continue
            targets = self._purchase_order_targets(purchase_order)
            if not targets:
                if self.client_id is None:
                    self.unattributed["purchase_order_shipping_count"] += 1
                    self.unattributed["purchase_order_shipping_amount"] += shipping_cost
                continue
            for (client_id, project_id), allocated_amount in allocate_amount(
                shipping_cost,
                ((target, Decimal("1")) for target in targets),
            ):
                self._add_amount(
                    client_id=client_id,
                    project_id=project_id,
                    field="shipping_costs",
                    amount=allocated_amount,
                )

    @staticmethod
    def _special_label(revenue_type: str) -> str:
        if revenue_type == ClientRevenueTypeChoices.PRO_BONO:
            return "Pro Bono"
        if revenue_type == ClientRevenueTypeChoices.BARTER:
            return "Barter"
        return "Cash"

    def _finalize_project(self, state: dict[str, Any]) -> dict[str, Any]:
        metrics = finalize_metrics(state["metrics"])
        return {
            "project_id": state["project_id"],
            "project_code": state["project_code"],
            "project_name": state["project_name"],
            "billing_type": state["billing_type"],
            "revenue_type": state["revenue_type"],
            "revenue_label": self._special_label(state["revenue_type"]),
            "excluded_from_cash_portfolio": state["revenue_type"]
            != ClientRevenueTypeChoices.CASH,
            "trade_margin": (
                metrics["gross_profit"]
                if state["revenue_type"] == ClientRevenueTypeChoices.BARTER
                else None
            ),
            **metrics,
        }

    def _portfolio_metrics(
        self,
        project_states: list[dict[str, Any]],
        revenue_type: str,
    ) -> dict[str, Any]:
        combined = new_metrics()
        matching_states = [
            state for state in project_states if state["revenue_type"] == revenue_type
        ]
        for state in matching_states:
            add_metrics(combined, state["metrics"])
        finalized = finalize_metrics(combined)
        finalized["trade_margin"] = (
            finalized["gross_profit"]
            if revenue_type == ClientRevenueTypeChoices.BARTER
            else None
        )
        finalized["project_count"] = len(matching_states)
        finalized["client_count"] = len(
            {
                state["client_id"]
                for state in matching_states
                if state.get("client_id") is not None
            }
        )
        return finalized

    def _build_report_warnings(self) -> None:
        if self.ambiguous_member_owner_ids:
            self.report_warnings.append(
                {
                    "code": "ambiguous_client_membership",
                    "count": len(self.ambiguous_member_owner_ids),
                    "message": (
                        f"{len(self.ambiguous_member_owner_ids)} client portal user(s) "
                        "belong to multiple client profiles. Records linked directly "
                        "to those users cannot be assigned automatically."
                    ),
                    "details": {
                        "user_ids": sorted(self.ambiguous_member_owner_ids),
                    },
                }
            )

        skipped_count = sum(
            int(self.unattributed[key])
            for key in (
                "product_line_count",
                "service_line_count",
                "shipment_count",
                "purchase_order_shipping_count",
            )
        )
        if skipped_count:
            self.report_warnings.append(
                {
                    "code": "costs_without_client",
                    "count": skipped_count,
                    "message": (
                        f"{skipped_count} cost record(s) could not be assigned to a "
                        "client and were excluded."
                    ),
                    "details": {
                        **self.unattributed,
                        "purchase_order_shipping_amount": money(
                            self.unattributed["purchase_order_shipping_amount"]
                        ),
                    },
                }
            )

    def _finalize(self) -> ProfitabilityReportResult:
        rows = []
        projects_by_client: dict[int, list[dict[str, Any]]] = {}
        portfolio_project_states: list[dict[str, Any]] = []

        for client_id, client in self.clients.items():
            projects = []
            project_states = list(client["projects"].values())
            for state in project_states:
                state["client_id"] = client_id
                portfolio_project_states.append(state)
                projects.append(self._finalize_project(state))
            projects.sort(
                key=lambda row: (
                    row["project_id"] is None,
                    (row["project_name"] or "").lower(),
                    row["project_id"] or 0,
                )
            )
            projects_by_client[client_id] = projects

            revenue_types_seen = client["revenue_types_seen"] or {
                client["revenue_type"]
            }
            has_mixed_revenue_types = len(revenue_types_seen) > 1
            reported_revenue_type = (
                "mixed" if has_mixed_revenue_types else next(iter(revenue_types_seen))
            )
            barter_states = [
                state
                for state in project_states
                if state["revenue_type"] == ClientRevenueTypeChoices.BARTER
            ]
            trade_margin = None
            if barter_states:
                barter_metrics = new_metrics()
                for state in barter_states:
                    add_metrics(barter_metrics, state["metrics"])
                trade_margin = money(
                    barter_metrics["trade_value"]
                    - barter_metrics["product_costs"]
                    - barter_metrics["service_costs"]
                    - barter_metrics["shipping_costs"]
                )
            rows.append(
                {
                    "client_id": client_id,
                    "client_name": client["client_name"],
                    "company_name": client["company_name"],
                    "billing_type": client["billing_type"],
                    "revenue_type": reported_revenue_type,
                    "configured_revenue_type": client["revenue_type"],
                    "revenue_types": sorted(revenue_types_seen),
                    "revenue_label": (
                        "Mixed"
                        if has_mixed_revenue_types
                        else self._special_label(reported_revenue_type)
                    ),
                    "has_mixed_revenue_types": has_mixed_revenue_types,
                    "excluded_from_cash_portfolio": (
                        ClientRevenueTypeChoices.CASH not in revenue_types_seen
                    ),
                    "trade_margin": trade_margin,
                    "project_count": len(projects),
                    **finalize_metrics(client["metrics"]),
                }
            )

        rows.sort(
            key=lambda row: ((row["client_name"] or "").lower(), row["client_id"])
        )
        self._build_report_warnings()
        return ProfitabilityReportResult(
            period={
                "date_from": self.date_from,
                "date_to": self.date_to,
                "inclusive": True,
                "date_basis": {
                    "revenue": "invoice.bill_date",
                    "product_costs": "customer_order.order_date",
                    "service_costs": "purchase_order.order_date",
                    "shipment_costs": "shipment.order_date",
                    "purchase_order_shipping_costs": "purchase_order.order_date",
                },
            },
            rows=rows,
            projects_by_client=projects_by_client,
            portfolio_totals={
                "cash": self._portfolio_metrics(
                    portfolio_project_states,
                    ClientRevenueTypeChoices.CASH,
                ),
                "pro_bono": self._portfolio_metrics(
                    portfolio_project_states,
                    ClientRevenueTypeChoices.PRO_BONO,
                ),
                "barter": self._portfolio_metrics(
                    portfolio_project_states,
                    ClientRevenueTypeChoices.BARTER,
                ),
            },
            warnings=self.report_warnings,
        )
