"""Team utilization report API and Excel export."""

from __future__ import annotations

import io
from typing import Any

from django.http import HttpResponse
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, OpenApiResponse, extend_schema
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter
from rest_framework import decorators, status, viewsets
from rest_framework.response import Response

from report.permissions import InternalReportPermission
from report.serializers.team_utilization import (
    TeamUtilizationQuerySerializer,
    TeamUtilizationResponseSerializer,
)
from report.services import TeamUtilizationReportService
from user.models import User

XLSX_CONTENT_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

REPORT_QUERY_PARAMETERS = [
    OpenApiParameter(
        "date_from",
        OpenApiTypes.DATE,
        description="Inclusive custom start date; date_to is also required.",
    ),
    OpenApiParameter(
        "date_to",
        OpenApiTypes.DATE,
        description="Inclusive custom end date; date_from is also required.",
    ),
    OpenApiParameter(
        "period",
        OpenApiTypes.STR,
        enum=[
            "this_month",
            "last_month",
            "monthly",
            "quarterly",
            "yearly",
            "ytd",
            "custom",
        ],
        default="this_month",
        description=(
            "Period preset. this_month is month-to-date; explicit dates resolve "
            "to a custom period."
        ),
    ),
    OpenApiParameter("year", {"type": "integer", "minimum": 1900, "maximum": 9998}),
    OpenApiParameter("month", {"type": "integer", "minimum": 1, "maximum": 12}),
    OpenApiParameter("quarter", {"type": "integer", "minimum": 1, "maximum": 4}),
]

HEADER_FILL = PatternFill("solid", fgColor="1F4E78")
HEADER_FONT = Font(bold=True, color="FFFFFF")
STATUS_FILLS = {
    "green": PatternFill("solid", fgColor="C6EFCE"),
    "yellow": PatternFill("solid", fgColor="FFEB9C"),
    "red": PatternFill("solid", fgColor="FFC7CE"),
    "neutral": PatternFill("solid", fgColor="E7E6E6"),
}

MEMBER_COLUMNS = (
    ("name", "Employee"),
    ("role_label", "Role"),
    ("category", "Category"),
    ("available_hours", "Available Hours"),
    ("ooo_hours", "OOO Hours"),
    ("billable_hours", "Billable Hours"),
    ("non_billable_hours", "Non-Billable Hours"),
    ("untracked_hours", "Untracked Hours"),
    ("utilization_rate", "Utilization %"),
    ("weighted_utilization_rate", "Weighted Utilization %"),
    ("status_label", "Status"),
    ("total_revenue", "Attributed Revenue"),
    ("revenue_per_hour", "Revenue / Billable Hour"),
    ("included_in_team_average", "Included in Team Average"),
)

SUMMARY_COLUMNS = (
    ("label", "Category"),
    ("member_count", "Members"),
    ("available_hours", "Available Hours"),
    ("ooo_hours", "OOO Hours"),
    ("billable_hours", "Billable Hours"),
    ("non_billable_hours", "Non-Billable Hours"),
    ("untracked_hours", "Untracked Hours"),
    ("utilization_rate", "Utilization %"),
    ("weighted_utilization_rate", "Weighted Utilization %"),
    ("status_label", "Status"),
    ("total_revenue", "Attributed Revenue"),
    ("revenue_per_hour", "Revenue / Billable Hour"),
)

TREND_COLUMNS = (
    ("employee", "Employee"),
    ("category", "Category"),
    ("month", "Month"),
    ("date_from", "Period Start"),
    ("date_to", "Period End"),
    ("available_hours", "Available Hours"),
    ("ooo_hours", "OOO Hours"),
    ("billable_hours", "Billable Hours"),
    ("non_billable_hours", "Non-Billable Hours"),
    ("untracked_hours", "Untracked Hours"),
    ("utilization_rate", "Utilization %"),
    ("weighted_utilization_rate", "Weighted Utilization %"),
    ("status_label", "Status"),
)


def excel_safe_value(value: Any) -> Any:
    if isinstance(value, str) and value.startswith(("=", "+", "-", "@", "\t", "\r")):
        return f"'{value}"
    return value


def _write_table(worksheet, columns, rows: list[dict[str, Any]]) -> None:
    worksheet.append([label for _key, label in columns])
    for cell in worksheet[1]:
        cell.font = HEADER_FONT
        cell.fill = HEADER_FILL

    column_index = {key: index + 1 for index, (key, _label) in enumerate(columns)}
    for row in rows:
        worksheet.append([excel_safe_value(row.get(key)) for key, _label in columns])
        row_number = worksheet.max_row
        for key in ("utilization_rate", "weighted_utilization_rate"):
            if key in column_index:
                worksheet.cell(row_number, column_index[key]).number_format = '0.00"%"'
        for key in ("total_revenue", "revenue_per_hour"):
            if key in column_index:
                worksheet.cell(
                    row_number, column_index[key]
                ).number_format = "$#,##0.00;[Red]-$#,##0.00"
        band = row.get("status_band")
        if band in STATUS_FILLS and "status_label" in column_index:
            worksheet.cell(
                row_number, column_index["status_label"]
            ).fill = STATUS_FILLS[band]

    worksheet.freeze_panes = "A2"
    if worksheet.max_row > 1:
        worksheet.auto_filter.ref = worksheet.dimensions
    for index, (_key, label) in enumerate(columns, start=1):
        longest = len(label)
        for row_number in range(2, worksheet.max_row + 1):
            value = worksheet.cell(row_number, index).value
            longest = max(longest, len(str(value)) if value is not None else 0)
        worksheet.column_dimensions[get_column_letter(index)].width = min(
            max(longest + 2, 12), 42
        )


def build_utilization_workbook(report: dict[str, Any]) -> Workbook:
    workbook = Workbook()
    summary_sheet = workbook.active
    summary_sheet.title = "Team Summary"
    summary_rows = [
        {"label": "Production Team", **report["team_average"]},
        {"label": "Leadership", **report["leadership_summary"]},
    ]
    _write_table(summary_sheet, SUMMARY_COLUMNS, summary_rows)

    members_sheet = workbook.create_sheet("Members")
    _write_table(members_sheet, MEMBER_COLUMNS, report["results"])

    trend_rows: list[dict[str, Any]] = []
    for member in report["results"]:
        trend_rows.extend(
            {
                "employee": member["name"],
                "category": member["category"],
                **point,
            }
            for point in member["monthly_trend"]
        )
    for label, summary in (
        ("Team Average", report["team_average"]),
        ("Leadership", report["leadership_summary"]),
    ):
        trend_rows.extend(
            {"employee": label, "category": summary["category"], **point}
            for point in summary["monthly_trend"]
        )
    trend_sheet = workbook.create_sheet("Monthly Trend")
    _write_table(trend_sheet, TREND_COLUMNS, trend_rows)

    parameters = [
        {"parameter": "Period", "value": report["period"]["label"]},
        {"parameter": "Period Selection", "value": report["period"]["selection"]},
        {"parameter": "Date From", "value": report["period"]["date_from"]},
        {"parameter": "Date To", "value": report["period"]["date_to"]},
        {
            "parameter": "Target Utilization %",
            "value": report["target"]["utilization_rate"],
        },
        {
            "parameter": "Significantly Below %",
            "value": report["target"]["significantly_below_rate"],
        },
        {
            "parameter": "Availability Calculation",
            "value": report["availability"]["calculation"],
        },
        {
            "parameter": "OOO Applied",
            "value": report["availability"]["ooo_applied"],
        },
        {
            "parameter": "OOO Source",
            "value": report["availability"]["ooo_source"] or "Not configured",
        },
        {
            "parameter": "Revenue Basis",
            "value": report["revenue_attribution"]["basis"],
        },
        {
            "parameter": "Revenue Attribution",
            "value": report["revenue_attribution"]["method"],
        },
        {
            "parameter": "Revenue Currency",
            "value": report["revenue_attribution"]["currency_code"],
        },
        {
            "parameter": "Source Revenue",
            "value": report["revenue_attribution"]["source_revenue"],
        },
        {
            "parameter": "Attributed Revenue",
            "value": report["revenue_attribution"]["attributed_revenue"],
        },
        {
            "parameter": "Excluded Contributor Revenue",
            "value": report["revenue_attribution"]["excluded_contributor_revenue"],
        },
        {
            "parameter": "Unallocated Revenue",
            "value": report["revenue_attribution"]["unallocated_revenue"],
        },
    ]
    parameters.extend(
        {
            "parameter": f"Warning: {warning['code']}",
            "value": warning["message"],
        }
        for warning in report["warnings"]
    )
    parameters_sheet = workbook.create_sheet("Parameters")
    _write_table(
        parameters_sheet,
        (("parameter", "Parameter"), ("value", "Value")),
        parameters,
    )
    return workbook


class TeamUtilizationReportViewSet(viewsets.GenericViewSet):
    """Per-person/team utilization, monthly trend, and Excel export."""

    queryset = User.objects.none()
    serializer_class = TeamUtilizationQuerySerializer
    permission_classes = [InternalReportPermission]
    filter_backends = []
    pagination_class = None

    def _validated_query(self, request) -> dict[str, Any]:
        serializer = self.get_serializer(data=request.query_params)
        serializer.is_valid(raise_exception=True)
        return serializer.validated_data

    @staticmethod
    def _build_report(query: dict[str, Any]) -> dict[str, Any]:
        return (
            TeamUtilizationReportService(
                date_from=query["resolved_date_from"],
                date_to=query["resolved_date_to"],
                period_selection=query["resolved_period"],
                period_label=query["resolved_label"],
            )
            .build()
            .as_dict()
        )

    @extend_schema(
        parameters=REPORT_QUERY_PARAMETERS,
        responses={
            200: TeamUtilizationResponseSerializer,
            400: OpenApiResponse(description="Invalid report query parameters."),
            403: OpenApiResponse(description="LFB management access is required."),
        },
    )
    def list(self, request, *args, **kwargs):
        query = self._validated_query(request)
        return Response(self._build_report(query))

    @extend_schema(
        parameters=REPORT_QUERY_PARAMETERS,
        responses={
            (200, XLSX_CONTENT_TYPE): OpenApiTypes.BINARY,
            204: OpenApiResponse(description="No active team members to export."),
            400: OpenApiResponse(description="Invalid report query parameters."),
            403: OpenApiResponse(description="LFB management access is required."),
        },
    )
    @decorators.action(detail=False, methods=["get"], url_path="export/xlsx")
    def export_xlsx(self, request):
        query = self._validated_query(request)
        report = self._build_report(query)
        if not report["results"]:
            return HttpResponse(status=status.HTTP_204_NO_CONTENT)

        workbook = build_utilization_workbook(report)
        buffer = io.BytesIO()
        workbook.save(buffer)
        buffer.seek(0)
        filename = (
            "Team Utilization "
            f"{report['period']['date_from']} to {report['period']['date_to']}.xlsx"
        )
        response = HttpResponse(buffer.getvalue(), content_type=XLSX_CONTENT_TYPE)
        response["Content-Disposition"] = f'attachment; filename="{filename}"'
        return response
