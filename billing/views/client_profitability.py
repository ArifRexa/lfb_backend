"""Client profitability report API views and response serializers."""

from __future__ import annotations

import io
from calendar import monthrange
from datetime import date
from typing import Any

from django.http import HttpResponse
from django.utils import timezone
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import (
    OpenApiParameter,
    OpenApiResponse,
    extend_schema,
    extend_schema_serializer,
)
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter
from rest_framework import decorators, permissions, serializers, status, viewsets
from rest_framework.exceptions import NotFound
from rest_framework.response import Response

from app.utils.pagination import StandardPagination
from billing.services.client_profitability import (
    ClientProfitabilityReportService,
    ProfitabilityReportResult,
)
from client.constants import ClientRevenueTypeChoices
from user.constants import UserRoleChoices
from user.models import User

XLSX_CONTENT_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

METRIC_COLUMNS = (
    ("cash_revenue", "Cash Revenue"),
    ("trade_value", "Trade Value"),
    ("trade_margin", "Trade Margin"),
    ("revenue", "Revenue"),
    ("paid_invoice_value", "Paid Invoice Value"),
    ("outstanding_invoice_value", "Outstanding Invoice Value"),
    ("invoice_count", "Invoice Count"),
    ("product_costs", "Product Costs"),
    ("service_costs", "Service Costs"),
    ("shipping_costs", "Shipping Costs"),
    ("labor_costs", "Labor Costs"),
    ("total_costs", "Total Costs"),
    ("gross_profit", "Gross Profit"),
    ("net_profit", "Net Profit"),
    ("gross_margin_percent", "Gross Margin %"),
    ("net_margin_percent", "Net Margin %"),
    ("gross_margin_band", "Gross Margin Band"),
    ("net_margin_band", "Net Margin Band"),
    ("missing_unit_cost_product_count", "Products Missing Unit Cost"),
    ("missing_unit_cost_line_count", "Lines Missing Unit Cost"),
    ("labor_cost_status", "Labor Cost Status"),
)

CLIENT_COLUMNS = (
    ("client_id", "Client ID"),
    ("client_name", "Client"),
    ("company_name", "Company"),
    ("billing_type", "Billing Type"),
    ("configured_revenue_type", "Configured Revenue Type"),
    ("revenue_type", "Reported Revenue Type"),
    ("revenue_types_text", "Revenue Types Included"),
    ("revenue_label", "Revenue Label"),
    ("has_mixed_revenue_types", "Has Mixed Revenue Types"),
    ("excluded_from_cash_portfolio", "Excluded From Cash Portfolio"),
    *METRIC_COLUMNS,
    ("project_count", "Project Count"),
    ("warning_text", "Warnings"),
)

PROJECT_COLUMNS = (
    ("client_id", "Client ID"),
    ("client_name", "Client"),
    ("project_id", "Project ID"),
    ("project_code", "Project Code"),
    ("project_name", "Project"),
    ("billing_type", "Billing Type"),
    ("revenue_type", "Revenue Type"),
    ("revenue_label", "Revenue Label"),
    ("excluded_from_cash_portfolio", "Excluded From Cash Portfolio"),
    *METRIC_COLUMNS,
    ("warning_text", "Warnings"),
)

AMOUNT_KEYS = {
    "cash_revenue",
    "trade_value",
    "trade_margin",
    "revenue",
    "paid_invoice_value",
    "outstanding_invoice_value",
    "product_costs",
    "service_costs",
    "shipping_costs",
    "labor_costs",
    "total_costs",
    "gross_profit",
    "net_profit",
}

MARGIN_FILLS = {
    "green": PatternFill("solid", fgColor="C6EFCE"),
    "yellow": PatternFill("solid", fgColor="FFEB9C"),
    "red": PatternFill("solid", fgColor="FFC7CE"),
    "not_applicable": PatternFill("solid", fgColor="E7E6E6"),
}

SORTABLE_FIELDS = {
    "client_id",
    "client_name",
    "company_name",
    "billing_type",
    "revenue_type",
    "revenue_label",
    "cash_revenue",
    "trade_value",
    "trade_margin",
    "revenue",
    "paid_invoice_value",
    "outstanding_invoice_value",
    "invoice_count",
    "product_costs",
    "service_costs",
    "shipping_costs",
    "labor_costs",
    "total_costs",
    "gross_profit",
    "net_profit",
    "gross_margin_percent",
    "net_margin_percent",
    "gross_margin_band",
    "net_margin_band",
    "missing_unit_cost_product_count",
    "project_count",
}

PROJECT_SORTABLE_FIELDS = (SORTABLE_FIELDS - {"client_name", "company_name"}) | {
    "project_id",
    "project_code",
    "project_name",
}


class InternalProfitabilityReportPermission(permissions.BasePermission):
    message = "Profitability reports are available to LFB management users only."
    allowed_roles = {
        UserRoleChoices.SUPER_ADMIN,
        UserRoleChoices.ADMIN,
        UserRoleChoices.OWNER,
        UserRoleChoices.PROJECT_MANAGER,
    }

    def has_permission(self, request, view) -> bool:
        return bool(
            request.user
            and request.user.is_authenticated
            and request.user.role in self.allowed_roles
        )


class ProfitabilityReportQuerySerializer(serializers.Serializer):
    date_from = serializers.DateField(required=False)
    date_to = serializers.DateField(required=False)
    from_date = serializers.DateField(required=False, write_only=True)
    to_date = serializers.DateField(required=False, write_only=True)
    bill_date_from = serializers.DateField(required=False, write_only=True)
    bill_date_to = serializers.DateField(required=False, write_only=True)
    period = serializers.ChoiceField(
        choices=("monthly", "quarterly", "ytd", "custom"),
        required=False,
    )
    year = serializers.IntegerField(min_value=1900, max_value=9999, required=False)
    month = serializers.IntegerField(min_value=1, max_value=12, required=False)
    quarter = serializers.IntegerField(min_value=1, max_value=4, required=False)
    client = serializers.IntegerField(min_value=1, required=False)
    ordering = serializers.CharField(required=False)
    include_pro_bono = serializers.BooleanField(required=False, default=True)
    include_barter = serializers.BooleanField(required=False, default=True)

    @staticmethod
    def _aliased_date(attrs: dict[str, Any], names: tuple[str, ...]) -> date | None:
        supplied = [attrs[name] for name in names if attrs.get(name) is not None]
        if len(set(supplied)) > 1:
            raise serializers.ValidationError(
                f"Conflicting date aliases supplied: {', '.join(names)}."
            )
        return supplied[0] if supplied else None

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        action = getattr(self.context.get("view"), "action", None)
        is_project_action = action == "projects"
        allowed_ordering_fields = (
            PROJECT_SORTABLE_FIELDS if is_project_action else SORTABLE_FIELDS
        )
        ordering = attrs.get("ordering") or (
            "project_name" if is_project_action else "client_name"
        )
        ordering_field = ordering[1:] if ordering.startswith("-") else ordering
        if ordering_field not in allowed_ordering_fields:
            raise serializers.ValidationError(
                {"ordering": f"Unsupported ordering field: {ordering_field}."}
            )
        attrs["ordering"] = ordering

        date_from = self._aliased_date(
            attrs,
            ("date_from", "from_date", "bill_date_from"),
        )
        date_to = self._aliased_date(
            attrs,
            ("date_to", "to_date", "bill_date_to"),
        )
        period = attrs.get("period")
        today = timezone.localdate()
        has_explicit_dates = date_from is not None or date_to is not None

        if has_explicit_dates and any(
            attrs.get(field) is not None for field in ("year", "month", "quarter")
        ):
            raise serializers.ValidationError(
                "year, month, and quarter cannot be combined with explicit dates."
            )

        if attrs.get("month") is not None and period != "monthly":
            raise serializers.ValidationError(
                {"month": "month can only be used with period=monthly."}
            )
        if attrs.get("quarter") is not None and period != "quarterly":
            raise serializers.ValidationError(
                {"quarter": "quarter can only be used with period=quarterly."}
            )
        if attrs.get("year") is not None and period not in {
            "monthly",
            "quarterly",
            "ytd",
        }:
            raise serializers.ValidationError(
                {"year": "year requires period=monthly, quarterly, or ytd."}
            )

        if has_explicit_dates:
            if date_from is None or date_to is None:
                raise serializers.ValidationError(
                    "Both date_from and date_to are required for a custom range."
                )
            resolved_period = "custom"
        elif period == "monthly":
            year = attrs.get("year", today.year)
            month = attrs.get("month", today.month)
            date_from = date(year, month, 1)
            date_to = date(year, month, monthrange(year, month)[1])
            resolved_period = "monthly"
        elif period == "quarterly":
            year = attrs.get("year", today.year)
            quarter = attrs.get("quarter", ((today.month - 1) // 3) + 1)
            first_month = (quarter - 1) * 3 + 1
            last_month = first_month + 2
            date_from = date(year, first_month, 1)
            date_to = date(year, last_month, monthrange(year, last_month)[1])
            resolved_period = "quarterly"
        elif period == "ytd":
            year = attrs.get("year", today.year)
            date_from = date(year, 1, 1)
            date_to = today if year == today.year else date(year, 12, 31)
            resolved_period = "ytd"
        elif period == "custom":
            raise serializers.ValidationError(
                "period=custom requires both date_from and date_to."
            )
        else:
            resolved_period = "all_time"

        if date_from and date_to and date_to < date_from:
            raise serializers.ValidationError(
                {"date_to": "date_to must be on or after date_from."}
            )

        attrs["resolved_date_from"] = date_from
        attrs["resolved_date_to"] = date_to
        attrs["resolved_period"] = resolved_period
        return attrs


def response_decimal_field(*, allow_null: bool = False) -> serializers.DecimalField:
    """Describe the numeric JSON values returned by the hand-built report."""

    return serializers.DecimalField(
        max_digits=24,
        decimal_places=3,
        allow_null=allow_null,
        coerce_to_string=False,
        read_only=True,
    )


class ProfitabilityWarningResponseSerializer(serializers.Serializer):
    code = serializers.CharField()
    count = serializers.IntegerField(required=False)
    line_count = serializers.IntegerField(required=False)
    message = serializers.CharField()
    details = serializers.JSONField(required=False)


class ProfitabilityMetricsResponseSerializer(serializers.Serializer):
    cash_revenue = response_decimal_field()
    trade_value = response_decimal_field()
    trade_margin = response_decimal_field(allow_null=True)
    revenue = response_decimal_field()
    paid_invoice_value = response_decimal_field()
    outstanding_invoice_value = response_decimal_field()
    product_costs = response_decimal_field()
    service_costs = response_decimal_field()
    shipping_costs = response_decimal_field()
    labor_costs = response_decimal_field()
    total_costs = response_decimal_field()
    gross_profit = response_decimal_field()
    net_profit = response_decimal_field()
    gross_margin_percent = response_decimal_field(allow_null=True)
    net_margin_percent = response_decimal_field(allow_null=True)
    gross_margin_band = serializers.ChoiceField(
        choices=("green", "yellow", "red", "not_applicable"),
        read_only=True,
    )
    net_margin_band = serializers.ChoiceField(
        choices=("green", "yellow", "red", "not_applicable"),
        read_only=True,
    )
    invoice_count = serializers.IntegerField(read_only=True)
    missing_unit_cost_product_count = serializers.IntegerField(read_only=True)
    missing_unit_cost_line_count = serializers.IntegerField(read_only=True)
    labor_cost_status = serializers.CharField(read_only=True)
    warnings = ProfitabilityWarningResponseSerializer(many=True, read_only=True)


class ClientProfitabilityRowResponseSerializer(ProfitabilityMetricsResponseSerializer):
    client_id = serializers.IntegerField(read_only=True)
    client_name = serializers.CharField(read_only=True)
    company_name = serializers.CharField(allow_blank=True, read_only=True)
    billing_type = serializers.CharField(allow_blank=True, read_only=True)
    configured_revenue_type = serializers.ChoiceField(
        choices=ClientRevenueTypeChoices.choices,
        read_only=True,
    )
    revenue_type = serializers.CharField(read_only=True)
    revenue_types = serializers.ListField(
        child=serializers.ChoiceField(choices=ClientRevenueTypeChoices.choices),
        read_only=True,
    )
    revenue_label = serializers.CharField(read_only=True)
    has_mixed_revenue_types = serializers.BooleanField(read_only=True)
    excluded_from_cash_portfolio = serializers.BooleanField(read_only=True)
    project_count = serializers.IntegerField(read_only=True)


class ProjectProfitabilityRowResponseSerializer(ProfitabilityMetricsResponseSerializer):
    project_id = serializers.IntegerField(allow_null=True, read_only=True)
    project_code = serializers.CharField(allow_null=True, read_only=True)
    project_name = serializers.CharField(read_only=True)
    billing_type = serializers.CharField(allow_blank=True, read_only=True)
    revenue_type = serializers.ChoiceField(
        choices=ClientRevenueTypeChoices.choices,
        read_only=True,
    )
    revenue_label = serializers.CharField(read_only=True)
    excluded_from_cash_portfolio = serializers.BooleanField(read_only=True)


class PortfolioProfitabilityResponseSerializer(ProfitabilityMetricsResponseSerializer):
    client_count = serializers.IntegerField(read_only=True)
    project_count = serializers.IntegerField(read_only=True)


class ProfitabilityPortfolioResponseSerializer(serializers.Serializer):
    cash = PortfolioProfitabilityResponseSerializer()
    pro_bono = PortfolioProfitabilityResponseSerializer(required=False)
    barter = PortfolioProfitabilityResponseSerializer(required=False)


class ProfitabilityDateBasisResponseSerializer(serializers.Serializer):
    revenue = serializers.CharField(read_only=True)
    product_costs = serializers.CharField(read_only=True)
    service_costs = serializers.CharField(read_only=True)
    shipment_costs = serializers.CharField(read_only=True)
    purchase_order_shipping_costs = serializers.CharField(read_only=True)


class ProfitabilityPeriodResponseSerializer(serializers.Serializer):
    date_from = serializers.DateField(allow_null=True, read_only=True)
    date_to = serializers.DateField(allow_null=True, read_only=True)
    inclusive = serializers.BooleanField(read_only=True)
    selection = serializers.ChoiceField(
        choices=("monthly", "quarterly", "ytd", "custom", "all_time"),
        read_only=True,
    )
    date_basis = ProfitabilityDateBasisResponseSerializer(read_only=True)


@extend_schema_serializer(many=False)
class ClientProfitabilityListResponseSerializer(serializers.Serializer):
    count = serializers.IntegerField(read_only=True)
    next = serializers.URLField(allow_null=True, read_only=True)
    previous = serializers.URLField(allow_null=True, read_only=True)
    period = ProfitabilityPeriodResponseSerializer(read_only=True)
    portfolio_totals = ProfitabilityPortfolioResponseSerializer(read_only=True)
    warnings = ProfitabilityWarningResponseSerializer(many=True, read_only=True)
    results = ClientProfitabilityRowResponseSerializer(many=True, read_only=True)


@extend_schema_serializer(many=False)
class ProjectProfitabilityListResponseSerializer(serializers.Serializer):
    count = serializers.IntegerField(read_only=True)
    next = serializers.URLField(allow_null=True, read_only=True)
    previous = serializers.URLField(allow_null=True, read_only=True)
    client = ClientProfitabilityRowResponseSerializer(read_only=True)
    period = ProfitabilityPeriodResponseSerializer(read_only=True)
    warnings = ProfitabilityWarningResponseSerializer(many=True, read_only=True)
    results = ProjectProfitabilityRowResponseSerializer(many=True, read_only=True)


REPORT_QUERY_PARAMETERS = [
    OpenApiParameter(
        "date_from", OpenApiTypes.DATE, description="Inclusive start date."
    ),
    OpenApiParameter("date_to", OpenApiTypes.DATE, description="Inclusive end date."),
    OpenApiParameter(
        "period",
        OpenApiTypes.STR,
        enum=["monthly", "quarterly", "ytd", "custom"],
        description="Optional preset; explicit dates take precedence.",
    ),
    OpenApiParameter("year", OpenApiTypes.INT),
    OpenApiParameter("month", OpenApiTypes.INT),
    OpenApiParameter("quarter", OpenApiTypes.INT),
    OpenApiParameter("client", OpenApiTypes.INT, description="Client user ID."),
    OpenApiParameter(
        "ordering",
        OpenApiTypes.STR,
        description="Any metric field, optionally prefixed with '-' for descending.",
    ),
    OpenApiParameter("include_pro_bono", OpenApiTypes.BOOL, default=True),
    OpenApiParameter("include_barter", OpenApiTypes.BOOL, default=True),
]


def warning_text(row: dict[str, Any]) -> str:
    return " | ".join(warning.get("message", "") for warning in row["warnings"])


def excel_safe_value(value: Any) -> Any:
    """Keep user-controlled text from becoming an Excel formula."""

    if isinstance(value, str) and value.startswith(("=", "+", "-", "@", "\t", "\r")):
        return f"'{value}"
    return value


def sort_report_rows(
    rows: list[dict[str, Any]],
    ordering: str,
    *,
    allowed_fields: set[str],
) -> list[dict[str, Any]]:
    descending = ordering.startswith("-")
    field = ordering[1:] if descending else ordering
    if field not in allowed_fields:
        field = "client_name" if "client_name" in allowed_fields else "project_name"

    def sort_value(row: dict[str, Any]) -> Any:
        value = row.get(field)
        return value.lower() if isinstance(value, str) else value

    present = [row for row in rows if row.get(field) is not None]
    missing = [row for row in rows if row.get(field) is None]
    present.sort(key=sort_value, reverse=descending)
    return [*present, *missing]


class ClientProfitabilityReportViewSet(viewsets.GenericViewSet):
    """Per-client profitability with a project drill-down and Excel export."""

    queryset = User.objects.none()
    pagination_class = StandardPagination
    serializer_class = ProfitabilityReportQuerySerializer
    permission_classes = [InternalProfitabilityReportPermission]
    filter_backends = []
    lookup_value_regex = r"\d+"

    def _validated_query(self, request) -> dict[str, Any]:
        serializer = self.get_serializer(data=request.query_params)
        serializer.is_valid(raise_exception=True)
        return serializer.validated_data

    @staticmethod
    def _filter_special_rows(
        rows: list[dict[str, Any]],
        query: dict[str, Any],
    ) -> list[dict[str, Any]]:
        if not query["include_pro_bono"]:
            rows = [
                row
                for row in rows
                if row["revenue_type"] != ClientRevenueTypeChoices.PRO_BONO
            ]
        if not query["include_barter"]:
            rows = [
                row
                for row in rows
                if row["revenue_type"] != ClientRevenueTypeChoices.BARTER
            ]
        return rows

    def _build_report(
        self,
        query: dict[str, Any],
        *,
        client_id: int | None = None,
    ) -> ProfitabilityReportResult:
        included_revenue_types = {ClientRevenueTypeChoices.CASH}
        if query["include_pro_bono"]:
            included_revenue_types.add(ClientRevenueTypeChoices.PRO_BONO)
        if query["include_barter"]:
            included_revenue_types.add(ClientRevenueTypeChoices.BARTER)
        report = ClientProfitabilityReportService(
            date_from=query["resolved_date_from"],
            date_to=query["resolved_date_to"],
            client_id=client_id if client_id is not None else query.get("client"),
            included_revenue_types=included_revenue_types,
        ).build()
        report.period["selection"] = query["resolved_period"]
        return report

    @staticmethod
    def _selected_portfolio_totals(
        report: ProfitabilityReportResult,
        query: dict[str, Any],
    ) -> dict[str, dict[str, Any]]:
        selected = {"cash": report.portfolio_totals["cash"]}
        if query["include_pro_bono"]:
            selected["pro_bono"] = report.portfolio_totals["pro_bono"]
        if query["include_barter"]:
            selected["barter"] = report.portfolio_totals["barter"]
        return selected

    @staticmethod
    def _add_metadata(
        response: Response,
        report: ProfitabilityReportResult,
        query: dict[str, Any],
    ) -> Response:
        results = response.data.pop("results")
        response.data["period"] = report.period
        response.data["portfolio_totals"] = (
            ClientProfitabilityReportViewSet._selected_portfolio_totals(report, query)
        )
        response.data["warnings"] = report.warnings
        response.data["results"] = results
        return response

    @extend_schema(
        parameters=REPORT_QUERY_PARAMETERS,
        responses={
            200: ClientProfitabilityListResponseSerializer,
            400: OpenApiResponse(description="Invalid report query parameters."),
            403: OpenApiResponse(description="LFB management access is required."),
        },
    )
    def list(self, request, *args, **kwargs):
        query = self._validated_query(request)
        report = self._build_report(query)
        rows = self._filter_special_rows(report.rows, query)
        rows = sort_report_rows(
            rows,
            query["ordering"],
            allowed_fields=SORTABLE_FIELDS,
        )
        page = self.paginate_queryset(rows)
        return self._add_metadata(self.get_paginated_response(page), report, query)

    @extend_schema(
        parameters=[
            *REPORT_QUERY_PARAMETERS,
            OpenApiParameter(
                "id",
                OpenApiTypes.INT,
                location=OpenApiParameter.PATH,
                required=True,
                description="Client user ID.",
            ),
        ],
        responses={
            200: ProjectProfitabilityListResponseSerializer,
            400: OpenApiResponse(description="Invalid report query parameters."),
            403: OpenApiResponse(description="LFB management access is required."),
            404: OpenApiResponse(description="Client not found."),
        },
    )
    @decorators.action(detail=True, methods=["get"], url_path="projects")
    def projects(self, request, pk=None):
        query = self._validated_query(request)
        try:
            client_id = int(pk)
        except (TypeError, ValueError) as exc:
            raise NotFound("Client not found.") from exc
        report = self._build_report(query, client_id=client_id)
        if not report.rows:
            raise NotFound("Client not found.")

        rows = self._filter_special_rows(report.projects_by_client[client_id], query)
        ordering = query["ordering"]
        field = ordering[1:] if ordering.startswith("-") else ordering
        if field not in PROJECT_SORTABLE_FIELDS:
            ordering = "project_name"
        rows = sort_report_rows(
            rows,
            ordering,
            allowed_fields=PROJECT_SORTABLE_FIELDS,
        )
        page = self.paginate_queryset(rows)
        response = self.get_paginated_response(page)
        results = response.data.pop("results")
        response.data["client"] = report.rows[0]
        response.data["period"] = report.period
        response.data["warnings"] = report.warnings
        response.data["results"] = results
        return response

    @extend_schema(
        parameters=REPORT_QUERY_PARAMETERS,
        responses={
            (200, XLSX_CONTENT_TYPE): OpenApiTypes.BINARY,
            204: OpenApiResponse(description="No matching clients to export."),
            400: OpenApiResponse(description="Invalid report query parameters."),
            403: OpenApiResponse(description="LFB management access is required."),
        },
    )
    @decorators.action(detail=False, methods=["get"], url_path="export/xlsx")
    def export_xlsx(self, request):
        query = self._validated_query(request)
        report = self._build_report(query)
        rows = self._filter_special_rows(report.rows, query)
        rows = sort_report_rows(
            rows,
            query["ordering"],
            allowed_fields=SORTABLE_FIELDS,
        )
        if not rows:
            return HttpResponse(status=status.HTTP_204_NO_CONTENT)

        workbook = self._build_workbook(report, rows, query)
        buffer = io.BytesIO()
        workbook.save(buffer)
        buffer.seek(0)

        date_from = report.period["date_from"] or "start"
        date_to = report.period["date_to"] or "present"
        filename = f"Client Profitability {date_from} to {date_to}.xlsx"
        response = HttpResponse(
            buffer.getvalue(),
            content_type=XLSX_CONTENT_TYPE,
        )
        response["Content-Disposition"] = f'attachment; filename="{filename}"'
        return response

    @classmethod
    def _build_workbook(
        cls,
        report: ProfitabilityReportResult,
        client_rows: list[dict[str, Any]],
        query: dict[str, Any],
    ) -> Workbook:
        workbook = Workbook()
        clients_sheet = workbook.active
        clients_sheet.title = "Clients"

        exported_client_ids = {row["client_id"] for row in client_rows}
        prepared_clients = [
            {
                **row,
                "revenue_types_text": ", ".join(row.get("revenue_types") or []),
                "warning_text": warning_text(row),
            }
            for row in client_rows
        ]
        cls._write_sheet(clients_sheet, CLIENT_COLUMNS, prepared_clients)

        project_rows = []
        client_names = {row["client_id"]: row["client_name"] for row in client_rows}
        for client_id in exported_client_ids:
            for row in cls._filter_special_rows(
                report.projects_by_client.get(client_id, []),
                query,
            ):
                project_rows.append(
                    {
                        **row,
                        "client_id": client_id,
                        "client_name": client_names[client_id],
                        "warning_text": warning_text(row),
                    }
                )
        project_rows = sort_report_rows(
            project_rows,
            "client_name",
            allowed_fields={"client_name"},
        )
        projects_sheet = workbook.create_sheet("Projects")
        cls._write_sheet(projects_sheet, PROJECT_COLUMNS, project_rows)

        portfolio_sheet = workbook.create_sheet("Portfolio Totals")
        portfolio_rows = []
        for revenue_type, metrics in cls._selected_portfolio_totals(
            report,
            query,
        ).items():
            portfolio_rows.append(
                {
                    "revenue_type": revenue_type,
                    "revenue_label": revenue_type.replace("_", " ").title(),
                    **metrics,
                    "warning_text": warning_text(metrics),
                }
            )
        portfolio_columns = (
            ("revenue_type", "Revenue Type"),
            ("revenue_label", "Revenue Label"),
            *METRIC_COLUMNS,
            ("client_count", "Client Count"),
            ("project_count", "Project Count"),
            ("warning_text", "Warnings"),
        )
        cls._write_sheet(portfolio_sheet, portfolio_columns, portfolio_rows)

        warnings_sheet = workbook.create_sheet("Report Warnings")
        warning_rows = [
            {
                "code": warning.get("code"),
                "count": warning.get("count"),
                "message": warning.get("message"),
                "details": str(warning.get("details") or ""),
            }
            for warning in report.warnings
        ]
        cls._write_sheet(
            warnings_sheet,
            (
                ("code", "Code"),
                ("count", "Count"),
                ("message", "Message"),
                ("details", "Details"),
            ),
            warning_rows,
        )

        parameters_sheet = workbook.create_sheet("Report Parameters")
        date_basis = report.period.get("date_basis") or {}
        included_revenue_types = ["cash"]
        if query["include_pro_bono"]:
            included_revenue_types.append("pro_bono")
        if query["include_barter"]:
            included_revenue_types.append("barter")
        parameter_rows = [
            {
                "parameter": "Generated At",
                "value": timezone.localtime().strftime("%Y-%m-%d %H:%M:%S %Z"),
            },
            {
                "parameter": "Period Selection",
                "value": report.period.get("selection") or "all_time",
            },
            {"parameter": "Date From", "value": report.period.get("date_from")},
            {"parameter": "Date To", "value": report.period.get("date_to")},
            {
                "parameter": "Date Range Inclusive",
                "value": report.period.get("inclusive", True),
            },
            {
                "parameter": "Client Filter",
                "value": query.get("client") or "All clients",
            },
            {"parameter": "Ordering", "value": query["ordering"]},
            {
                "parameter": "Revenue Types Included",
                "value": ", ".join(included_revenue_types),
            },
            {
                "parameter": "Labor Cost Treatment",
                "value": "Not calculated; reported as $0.00",
            },
            {
                "parameter": "Product Cost Basis",
                "value": "CO quantity × current Product.unit_cost",
            },
            {
                "parameter": "Revenue Classification Basis",
                "value": "Current client/project revenue type configuration",
            },
            {
                "parameter": "Shared PO Freight Allocation",
                "value": "Equal split across distinct client/project targets",
            },
        ]
        parameter_rows.extend(
            {
                "parameter": f"Date Basis: {metric}",
                "value": basis,
            }
            for metric, basis in date_basis.items()
        )
        cls._write_sheet(
            parameters_sheet,
            (("parameter", "Parameter"), ("value", "Value")),
            parameter_rows,
        )
        return workbook

    @staticmethod
    def _write_sheet(
        worksheet,
        columns: tuple[tuple[str, str], ...],
        rows: list[dict[str, Any]],
    ) -> None:
        worksheet.append([label for _key, label in columns])
        for cell in worksheet[1]:
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor="1F4E78")

        column_indexes = {key: index + 1 for index, (key, _label) in enumerate(columns)}
        for row in rows:
            worksheet.append(
                [excel_safe_value(row.get(key)) for key, _label in columns]
            )
            row_number = worksheet.max_row
            for key in AMOUNT_KEYS:
                if key in column_indexes:
                    worksheet.cell(
                        row_number, column_indexes[key]
                    ).number_format = "$#,##0.00;[Red]-$#,##0.00"
            for key in ("gross_margin_percent", "net_margin_percent"):
                if key in column_indexes:
                    cell = worksheet.cell(row_number, column_indexes[key])
                    cell.number_format = '0.00"%"'
                    band = row.get(key.replace("percent", "band"))
                    if band in MARGIN_FILLS:
                        cell.fill = MARGIN_FILLS[band]

        worksheet.freeze_panes = "A2"
        worksheet.auto_filter.ref = worksheet.dimensions
        for column_number, (_key, label) in enumerate(columns, start=1):
            values = [label, *(row.get(_key) for row in rows)]
            width = min(
                max(
                    (len(str(value)) for value in values if value is not None),
                    default=8,
                )
                + 2,
                60,
            )
            worksheet.column_dimensions[get_column_letter(column_number)].width = width
