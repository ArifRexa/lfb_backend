import io
import json
from datetime import date, datetime, timedelta
from decimal import Decimal
from itertools import groupby
from typing import Any, Literal, Protocol

import polars as pl
from django.db import models
from django.db.models import Q, QuerySet
from django.http import HttpResponse
from django.template.loader import render_to_string
from django.utils import timezone
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import decorators, generics, response, viewsets
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from styleframe import StyleFrame, Styler

from app.utils import get_last_date_of_week
from app.utils.filters import BaseModelFilterSet
from app.utils.pagination import DummyPagination, StandardPagination
from app.utils.validators import AnalyticsData
from user.constants import UserRoleChoices
from user.models import User


class AudienceFilterFn(Protocol):
    """
    A callable used to filter querysets based on a user.

    Parameters
    ----------
    user : User
        The user instance used to build the filter condition.

    Returns
    -------
    Q
        A `django.db.models.Q` object representing the filter to apply.
    """

    def __call__(self, user: User) -> Q: ...


class BaseListView(generics.ListAPIView):
    ordering = ["-id"]
    pagination_class = StandardPagination
    filterset_class = BaseModelFilterSet
    audience_lookups: dict[UserRoleChoices, AudienceFilterFn | str] = {}
    ordering_fields: str | list[str] = "__all__"
    ordering_field_map = {}
    extra_search_fields = []

    def paginate_queryset(self, queryset):
        if self.request.query_params.get("paginate", "").lower() in (
            "false",
            "0",
            "no",
        ):
            self._paginator = DummyPagination()
            return self._paginator.paginate_queryset(queryset, self.request, view=self)
        return super().paginate_queryset(queryset)


def _refresh_generated_fields(instance: models.Model | None) -> None:
    """Reload DB-computed GeneratedField columns; Django returns them only on INSERT."""
    if instance is None or instance.pk is None:
        return
    names = [
        field.attname
        for field in instance._meta.concrete_fields
        if isinstance(field, models.GeneratedField)
    ]
    if names:
        instance.refresh_from_db(fields=names)


@extend_schema(
    parameters=[
        OpenApiParameter(
            name="extend_fields",
            type=str,
            many=True,
        ),
        OpenApiParameter(
            name="paginate",
            type=OpenApiTypes.BOOL,
            location=OpenApiParameter.QUERY,
            required=False,
            default=True,
            description=(
                "When true (default), list responses use standard page size (50). "
                "When false, returns all matching rows in one page."
            ),
        ),
    ]
)
class BaseModelViewSet(
    BaseListView,
    viewsets.ModelViewSet,
):
    action_serializers = {}
    action_querysets = {}

    def get_queryset(self):
        if self.action in self.action_querysets:
            return self.action_querysets[self.action]
        return super().get_queryset()

    def get_serializer_class(self):
        action = self.action
        version = getattr(self.request, "version", None)

        if version:
            return self.action_serializers.get(
                f"{action}_{version}",
                self.action_serializers.get(action, self.serializer_class),
            )

        return self.action_serializers.get(action, self.serializer_class)

    def get_serializer_context(self):
        context = super().get_serializer_context()
        if extendable_fields := self.request.query_params.get(
            "extend_fields",
            "",
        ):
            context["extendable_fields"] = extendable_fields.split(",")
        return context

    def perform_create(self, serializer):
        super().perform_create(serializer)
        _refresh_generated_fields(serializer.instance)

    def perform_update(self, serializer):
        super().perform_update(serializer)
        _refresh_generated_fields(serializer.instance)


class AnalyticsDataViewMixin(generics.ListAPIView):
    analytics_data: AnalyticsData

    def get_aggregation_queryset(self):
        return self.filter_queryset(self.get_queryset())

    def list(self, request, *args, **kwargs):
        qs = self.get_aggregation_queryset()
        analytics_data = self.analytics_data
        for item in analytics_data:
            if item.key in qs:
                item.value = qs[item.key]
        return response.Response(json.loads(analytics_data.model_dump_json()))


@extend_schema(
    parameters=[
        OpenApiParameter(
            name="interval_type",
            description="Type of interval for the graph data",
            required=False,
            type=OpenApiTypes.STR,
            enum=["weekly", "monthly", "yearly"],
        ),
    ],
)
class AnalyticsGraphViewMixin(generics.ListAPIView):
    interval_type_annotations = {
        "weekly": "created_at__week",
        "monthly": "created_at__month",
        "yearly": "created_at__year",
    }
    interval_type: Literal["weekly", "monthly", "yearly"]

    def get_queryset(self):
        """Must return: data, interval_data, year"""
        raise NotImplementedError

    def map_weekly_data(self, item):
        item["label_x"] = get_last_date_of_week(
            year=item.get("year"), week=item.get("interval_data")
        ).strftime("%Y-%m-%d")
        item["label_y"] = f"${item.get('data')}"
        return item

    def map_monthly_data(self, item):
        month = item.get("interval_data")
        year = item.get("year")
        date_obj = datetime(year, month, 1)

        item["label_x"] = f"{date_obj.strftime('%b, %Y')}"
        item["label_y"] = f"${item.get('data')}"
        return item

    def map_yearly_data(self, item):
        item["label_x"] = f"{item.get('interval_data')}"
        item["label_y"] = f"${item.get('data')}"
        return item

    def get_graph_data(
        self, qs: QuerySet, interval_type: Literal["weekly", "monthly", "yearly"]
    ):
        data = []
        if interval_type == "weekly":
            data = map(lambda x: self.map_weekly_data(x), qs)
        elif interval_type == "monthly":
            data = map(lambda x: self.map_monthly_data(x), qs)
        elif interval_type == "yearly":
            data = map(lambda x: self.map_yearly_data(x), qs)
        return list(data)

    def list(self, request, *args, **kwargs):
        interval_type = request.query_params.get("interval_type", "monthly")
        self.interval_type = interval_type
        data = self.get_graph_data(
            self.filter_queryset(self.get_queryset()),
            interval_type,
        )
        return response.Response(data)


class NestedViewSetMixin(BaseModelViewSet):
    parent_lookup_kwargs = {}  # key: lookup from url, value: field to lookup. i.e. unit_pk: unit

    def get_parent_lookup_filters(self):
        filters = {}
        kwargs = self.kwargs
        for k, v in self.parent_lookup_kwargs.items():
            if k in kwargs:
                filters[v] = kwargs[k]
        return filters

    def get_queryset(self):
        return super().get_queryset().filter(**self.get_parent_lookup_filters())


class ExportMixin:
    def __init__(self, url_path="export", queryset=None) -> None:
        self.url_path = url_path
        self.custom_queryset = queryset

    @staticmethod
    def get_export_columns(request, default_columns: list) -> list:
        raw = request.query_params.get("fields", "").strip()
        if not raw:
            return list(default_columns)
        default_set = set(default_columns)
        return [f.strip() for f in raw.split(",") if f.strip() in default_set]

    @staticmethod
    def _serialize_export_value(value):
        if value is None:
            return ""
        if isinstance(value, datetime):
            return value.strftime("%Y-%m-%d %H:%M:%S")
        if isinstance(value, date):
            return value.strftime("%Y-%m-%d")
        if isinstance(value, timedelta):
            return str(value)
        return value

    @staticmethod
    def prepare_export_rows(
        queryset,
        columns: list,
        rename_columns: dict | None = None,
        ordered_column: list | None = None,
        format_types: list | None = None,
    ):
        rename_columns = rename_columns or {}
        ordered_column = ordered_column or []
        format_types = format_types or []
        data = list(queryset.values(*columns))
        if not data:
            return [], []

        if format_types:
            for row in data:
                for formatter in format_types:
                    if callable(formatter):
                        for col in columns:
                            if col in row:
                                row[col] = formatter(col, row[col])

        col_order = ordered_column or columns
        if ordered_column:
            col_order = [c for c in ordered_column if c in columns] + [
                c for c in columns if c not in ordered_column
            ]

        headers = [rename_columns.get(col, col) for col in col_order]
        rows = []
        for row in data:
            rows.append(
                [ExportMixin._serialize_export_value(row.get(col)) for col in col_order]
            )
        return headers, rows

    def get_export_file_name(self):
        now = timezone.now()
        try:
            filename = f"""{self.__class__.__name__.replace("ViewSet", "")}"""
        except Exception:
            filename = "file"
        return f"""{filename} {now.strftime("%m-%d-%Y")}"""

    @decorators.action(detail=False, methods=["get"], url_path="export/xlsx")
    def export_xlsx(
        self,
        request,
        queryset: QuerySet | None = None,
        columns: list = [],
        rename_columns: dict = {},
        ordered_column=None,
        exclude_columns=None,
        change_types=None,
        format_types=None,
        currency_columns=None,
        summary_aggregations=None,
        summary_label="Total",
        summary_label_column=None,
        group_by_column=None,
        group_summary_aggregations=None,
        group_summary_label="Total",
        filename="",
        *args,
        **kwargs,
    ):
        queryset = queryset if queryset else self.filter_queryset(self.get_queryset())
        columns = self.get_export_columns(request, columns)
        if ordered_column:
            ordered_column = [c for c in ordered_column if c in columns] + [
                c for c in columns if c not in ordered_column
            ]
        rename_columns = {
            k: v for k, v in (rename_columns or {}).items() if k in columns
        }
        if getattr(queryset, "_fields", None) is not None:
            data = [{col: row.get(col) for col in columns} for row in queryset]
        else:
            data = list(queryset.values(*columns))
        rename_columns = rename_columns or {}
        ordered_column = ordered_column or []
        exclude_columns = exclude_columns or []
        change_types = change_types or {}
        format_types = format_types or []
        currency_columns = currency_columns or []
        summary_aggregations = summary_aggregations or {}
        group_summary_aggregations = group_summary_aggregations or {}

        if not data:
            return HttpResponse("No data to export", status=204)
        # Polars infers schema from the first N rows by default; when early rows
        # contain only nulls (common with optional relations), later string
        # values can fail to append. Scan all rows to infer a stable schema.
        try:
            df = pl.DataFrame(data, infer_schema_length=None)
        except TypeError:
            # Backwards-compat for older Polars versions that don't accept None.
            df = pl.DataFrame(data, infer_schema_length=len(data))

        if ordered_column:
            cols = [c for c in ordered_column if c in df.columns] + [
                c for c in df.columns if c not in ordered_column
            ]
            df = df.select(cols)

        for col, dtype in change_types.items():
            if col in df.columns:
                try:
                    df = df.with_columns(df[col].cast(dtype).alias(col))
                except Exception:
                    pass

        if format_types:
            for f in format_types:
                if callable(f):
                    for col in df.columns:
                        try:
                            df = df.with_columns(
                                df[col].map_elements(lambda v: f(col, v)).alias(col)
                            )
                        except pl.exceptions.ComputeError:
                            # Polars cannot infer output dtype when a column is all-null
                            # and skip_nulls=True prevents the callback from being called.
                            # Retry with an explicit object dtype and include null values.
                            df = df.with_columns(
                                df[col]
                                .map_elements(
                                    lambda v: f(col, v),
                                    return_dtype=pl.Object,
                                    skip_nulls=False,
                                )
                                .alias(col)
                            )

        for col in currency_columns:
            if col in df.columns:
                try:
                    df = df.with_columns(
                        df[col].cast(pl.Float64, strict=False).alias(col)
                    )
                except Exception:
                    pass

        source_df = df
        if group_by_column and group_by_column in df.columns:
            df = self._insert_export_group_sections(
                df,
                group_by_column,
                group_summary_aggregations=group_summary_aggregations,
                group_summary_label=group_summary_label,
                group_summary_label_column=group_by_column,
            )

        if summary_aggregations:
            df = self._append_export_summary_row(
                df,
                summary_aggregations,
                summary_label=summary_label,
                summary_label_column=summary_label_column,
                source_df=source_df,
            )

        df = df.rename(rename_columns)
        df = df.drop([c for c in exclude_columns if c in df.columns])

        # convert date and datetime cols to str
        for col, dtype in zip(df.columns, df.dtypes):
            if dtype == pl.Datetime:
                df = df.with_columns(
                    df[col].dt.strftime("%Y-%m-%dT%H:%M:%S").alias(col)
                )
            elif dtype == pl.Date:
                df = df.with_columns(df[col].dt.strftime("%Y-%m-%d").alias(col))

        bytes_io = io.BytesIO()
        sf = StyleFrame(df.to_dicts())
        currency_headers = [
            rename_columns.get(col, col)
            for col in currency_columns
            if rename_columns.get(col, col) in df.columns
        ]
        if currency_headers:
            sf.apply_column_style(
                cols_to_style=currency_headers,
                styler_obj=Styler(
                    number_format="$#,##0.00",
                    horizontal_alignment="right",
                ),
                use_default_formats=False,
                style_header=False,
            )
        non_currency_headers = [
            col for col in df.columns if col not in currency_headers
        ]
        if non_currency_headers:
            sf.apply_column_style(
                cols_to_style=non_currency_headers,
                styler_obj=Styler(horizontal_alignment="center"),
                use_default_formats=False,
                style_header=False,
            )

        with StyleFrame.ExcelWriter(bytes_io) as writer:
            sf.to_excel(writer, best_fit=list(df.columns))
        filename = f"{filename or self.get_export_file_name()}.xlsx"
        response = HttpResponse(
            bytes_io.getvalue(),
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        response["Content-Disposition"] = f'attachment; filename="{filename}"'
        return response

    def export_xlsx_sectioned(
        self,
        request,
        queryset: QuerySet | None = None,
        columns: list | None = None,
        rename_columns: dict | None = None,
        ordered_column=None,
        currency_columns=None,
        summary_aggregations=None,
        group_by_column: str | None = None,
        group_summary_aggregations=None,
        filename="",
        title="",
        from_date=None,
        to_date=None,
        *args,
        **kwargs,
    ):
        queryset = queryset if queryset else self.filter_queryset(self.get_queryset())
        columns = self.get_export_columns(request, columns or [])
        if ordered_column:
            columns = [c for c in ordered_column if c in columns] + [
                c for c in columns if c not in ordered_column
            ]
        rename_columns = {
            k: v for k, v in (rename_columns or {}).items() if k in columns
        }
        currency_columns = currency_columns or []
        summary_aggregations = summary_aggregations or {}
        group_summary_aggregations = (
            group_summary_aggregations or summary_aggregations
        )
        if not group_by_column:
            return HttpResponse("group_by_column is required", status=400)

        fetch_columns = list(columns)
        if group_by_column not in fetch_columns:
            fetch_columns.append(group_by_column)

        if getattr(queryset, "_fields", None) is not None:
            data = [{col: row.get(col) for col in fetch_columns} for row in queryset]
        else:
            data = list(queryset.values(*fetch_columns))
        if not data:
            return HttpResponse("No data to export", status=204)

        def sort_key(row):
            name = row.get(group_by_column)
            return (name is None, str(name or "").lower(), row.get("id") or 0)

        data.sort(key=sort_key)
        body_columns = [c for c in columns if c != group_by_column]
        headers = [rename_columns.get(col, col) for col in body_columns]
        ncols = len(body_columns)
        currency_set = set(currency_columns)

        banner_fill = PatternFill("solid", fgColor="DCE6D8")
        header_fill = PatternFill("solid", fgColor="2F2F2F")
        banner_font = Font(bold=True, size=12)
        header_font = Font(bold=True, color="FFFFFF")
        title_font = Font(bold=True, size=14)
        center = Alignment(horizontal="center", vertical="center")
        left = Alignment(horizontal="left", vertical="center")
        right = Alignment(horizontal="right", vertical="center")

        wb = Workbook()
        ws = wb.active
        ws.title = (title or "Report")[:31]

        row_idx = 1
        ws.cell(row=row_idx, column=1, value=title or filename or "Report").font = (
            title_font
        )
        date_range = self._sectioned_date_range_label(from_date, to_date)
        if date_range and ncols:
            cell = ws.cell(row=row_idx, column=ncols, value=date_range)
            cell.alignment = Alignment(horizontal="right", vertical="center")
            cell.font = Font(bold=True)
        row_idx += 2

        for group_key, group in groupby(
            data, key=lambda row: row.get(group_by_column)
        ):
            group_rows = list(group)
            banner = group_key or "Unknown"
            ws.merge_cells(
                start_row=row_idx,
                start_column=1,
                end_row=row_idx,
                end_column=max(ncols, 1),
            )
            banner_cell = ws.cell(row=row_idx, column=1, value=banner)
            banner_cell.fill = banner_fill
            banner_cell.font = banner_font
            banner_cell.alignment = left
            for col_idx in range(2, ncols + 1):
                ws.cell(row=row_idx, column=col_idx).fill = banner_fill
            row_idx += 1

            for col_idx, header in enumerate(headers, start=1):
                cell = ws.cell(row=row_idx, column=col_idx, value=header)
                cell.fill = header_fill
                cell.font = header_font
                cell.alignment = center
            row_idx += 1

            for record in group_rows:
                for col_idx, col in enumerate(body_columns, start=1):
                    value = self._sectioned_export_cell_value(record.get(col))
                    cell = ws.cell(row=row_idx, column=col_idx, value=value)
                    if col in currency_set and isinstance(value, (int, float)):
                        cell.number_format = "$#,##0.00"
                        cell.alignment = right
                    elif isinstance(value, datetime):
                        cell.number_format = "M/D/YYYY"
                        cell.alignment = center
                    else:
                        cell.alignment = center
                row_idx += 1

            totals = self._summary_values_from_rows(
                group_rows,
                body_columns,
                group_summary_aggregations,
                banner,
                body_columns[0] if body_columns else group_by_column,
            )
            for col_idx, col in enumerate(body_columns, start=1):
                value = totals.get(col)
                if col_idx == 1:
                    value = banner
                else:
                    value = self._sectioned_export_cell_value(value)
                cell = ws.cell(row=row_idx, column=col_idx, value=value)
                cell.fill = banner_fill
                cell.font = Font(bold=True)
                if col in currency_set and isinstance(value, (int, float)):
                    cell.number_format = "$#,##0.00"
                    cell.alignment = right
                else:
                    cell.alignment = left if col_idx == 1 else center
            row_idx += 2

        if summary_aggregations and body_columns:
            grand = self._summary_values_from_rows(
                data,
                body_columns,
                summary_aggregations,
                "Grand Total",
                body_columns[0],
            )
            for col_idx, col in enumerate(body_columns, start=1):
                value = grand.get(col)
                if col_idx == 1:
                    value = "Grand Total"
                else:
                    value = self._sectioned_export_cell_value(value)
                cell = ws.cell(row=row_idx, column=col_idx, value=value)
                cell.fill = banner_fill
                cell.font = Font(bold=True)
                if col in currency_set and isinstance(value, (int, float)):
                    cell.number_format = "$#,##0.00"
                    cell.alignment = right
                else:
                    cell.alignment = left if col_idx == 1 else center

        for col_idx, col in enumerate(body_columns, start=1):
            max_len = len(str(headers[col_idx - 1])) if headers else 10
            letter = get_column_letter(col_idx)
            for cell in ws[letter]:
                if cell.value is not None:
                    max_len = max(max_len, min(len(str(cell.value)), 40))
            ws.column_dimensions[letter].width = max(max_len + 2, 12)

        bytes_io = io.BytesIO()
        wb.save(bytes_io)
        filename = f"{filename or self.get_export_file_name()}.xlsx"
        response = HttpResponse(
            bytes_io.getvalue(),
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        response["Content-Disposition"] = f'attachment; filename="{filename}"'
        return response

    @staticmethod
    def _sectioned_date_range_label(from_date, to_date) -> str:
        def fmt(value):
            if value is None or value == "":
                return ""
            if isinstance(value, datetime):
                value = value.date()
            if isinstance(value, date):
                return f"{value.month}/{value.day}/{value.year}"
            return str(value)

        start = fmt(from_date)
        end = fmt(to_date)
        if start and end:
            return f"Date Range: {start} - {end}"
        if start:
            return f"Date Range: {start}"
        if end:
            return f"Date Range: {end}"
        return ""

    @staticmethod
    def _sectioned_export_cell_value(value):
        if value is None:
            return None
        if isinstance(value, datetime):
            if timezone.is_aware(value):
                value = timezone.localtime(value)
            return value.replace(tzinfo=None)
        if isinstance(value, timedelta):
            return str(value)
        if isinstance(value, Decimal):
            return float(value)
        return value

    @staticmethod
    def _export_summary_label_column(df: pl.DataFrame, summary_label_column: str | None) -> str:
        if summary_label_column in df.columns:
            return summary_label_column
        return df.columns[0]

    @staticmethod
    def _summary_values_from_rows(
        rows: list[dict],
        columns: list[str],
        summary_aggregations: dict,
        summary_label: str,
        label_col: str,
    ) -> dict[str, Any]:
        footer_values: dict[str, Any] = {col: None for col in columns}
        footer_values[label_col] = summary_label
        for col, agg in summary_aggregations.items():
            if col not in columns:
                continue
            values = [row.get(col) for row in rows if row.get(col) is not None]
            if not values:
                continue
            try:
                if agg == "avg":
                    footer_values[col] = sum(values) / len(values)
                else:
                    footer_values[col] = sum(values)
            except TypeError:
                footer_values[col] = None
        return footer_values

    @classmethod
    def _insert_export_group_sections(
        cls,
        df: pl.DataFrame,
        group_by_column: str,
        group_summary_aggregations: dict | None = None,
        group_summary_label: str = "Total",
        group_summary_label_column: str | None = None,
    ) -> pl.DataFrame:
        group_summary_aggregations = group_summary_aggregations or {}
        label_col = cls._export_summary_label_column(df, group_summary_label_column)
        columns = list(df.columns)
        rows = df.to_dicts()

        def sort_key(row):
            name = row.get(group_by_column)
            return (name is None, str(name or "").lower(), row.get("id") or 0)

        rows.sort(key=sort_key)
        out: list[dict[str, Any]] = []
        for key, group in groupby(rows, key=lambda row: row.get(group_by_column)):
            group_rows = list(group)
            header = {col: None for col in columns}
            header[group_by_column] = key
            out.append(header)
            out.extend(group_rows)
            if group_summary_aggregations:
                out.append(
                    cls._summary_values_from_rows(
                        group_rows,
                        columns,
                        group_summary_aggregations,
                        group_summary_label,
                        label_col,
                    )
                )
        try:
            return pl.DataFrame(out, infer_schema_length=None)
        except TypeError:
            return pl.DataFrame(out, infer_schema_length=len(out))

    @classmethod
    def _append_export_summary_row(
        cls,
        df: pl.DataFrame,
        summary_aggregations: dict,
        summary_label: str = "Total",
        summary_label_column: str | None = None,
        source_df: pl.DataFrame | None = None,
    ) -> pl.DataFrame:
        if df.is_empty() or not df.columns:
            return df
        source = source_df if source_df is not None else df
        if source.is_empty():
            return df

        label_col = cls._export_summary_label_column(df, summary_label_column)
        footer_values = cls._summary_values_from_rows(
            source.to_dicts(),
            list(df.columns),
            summary_aggregations,
            summary_label,
            label_col,
        )

        if df.schema[label_col] not in (pl.Utf8, pl.String):
            df = df.with_columns(pl.col(label_col).cast(pl.Utf8))

        footer = pl.DataFrame({col: [footer_values[col]] for col in df.columns})
        casts = []
        for col, dtype in zip(df.columns, df.dtypes):
            if col == label_col:
                casts.append(pl.col(col).cast(pl.Utf8))
            else:
                try:
                    casts.append(pl.col(col).cast(dtype, strict=False))
                except Exception:
                    casts.append(pl.col(col))
        footer = footer.with_columns(casts)
        try:
            return pl.concat([df, footer], how="vertical")
        except Exception:
            return pl.concat([df, footer], how="vertical_relaxed")

    @staticmethod
    def _slice_export_table_sections(headers, rows, col_order, table_sections):
        sections = []
        for section in table_sections:
            section_cols = [c for c in section["columns"] if c in col_order]
            if not section_cols:
                continue
            indices = [col_order.index(c) for c in section_cols]
            sections.append(
                {
                    "title": section.get("title", ""),
                    "headers": [headers[i] for i in indices],
                    "rows": [[row[i] for i in indices] for row in rows],
                }
            )
        return sections

    def export_pdf(
        self,
        request,
        queryset: QuerySet | None = None,
        template_name: str = "",
        columns: list | None = None,
        rename_columns: dict | None = None,
        ordered_column: list | None = None,
        format_types: list | None = None,
        filename: str = "",
        title: str = "",
        table_sections: list | None = None,
        prepared_export: tuple[list, list] | None = None,
        extra_context: dict | None = None,
        *args,
        **kwargs,
    ):
        context = {
            "title": title or self.get_export_file_name(),
            "generated_at": timezone.now().strftime("%Y-%m-%d %H:%M:%S"),
            **(extra_context or {}),
        }

        if prepared_export:
            headers, rows = prepared_export
        else:
            queryset = (
                queryset if queryset else self.filter_queryset(self.get_queryset())
            )
            columns = self.get_export_columns(request, columns or [])
            if not columns:
                return HttpResponse("No columns to export", status=400)

            ordered_column = ordered_column or columns
            ordered_column = [c for c in ordered_column if c in columns] + [
                c for c in columns if c not in ordered_column
            ]
            rename_columns = {
                k: v for k, v in (rename_columns or {}).items() if k in columns
            }

            headers, rows = self.prepare_export_rows(
                queryset,
                columns=columns,
                rename_columns=rename_columns,
                ordered_column=ordered_column,
                format_types=format_types,
            )
            col_order = [c for c in ordered_column if c in columns] + [
                c for c in columns if c not in ordered_column
            ]
            if table_sections:
                context["table_sections"] = self._slice_export_table_sections(
                    headers, rows, col_order, table_sections
                )
                if not context["table_sections"]:
                    return HttpResponse("No data to export", status=204)

        if not rows:
            return HttpResponse("No data to export", status=204)

        if not context.get("table_sections"):
            context["headers"] = headers
            context["rows"] = rows
        try:
            from xhtml2pdf import pisa
        except ImportError:
            return HttpResponse(
                "PDF export requires xhtml2pdf. Run: uv sync",
                status=503,
            )

        html = render_to_string(template_name, context)
        pdf_buffer = io.BytesIO()
        pdf_status = pisa.CreatePDF(html, dest=pdf_buffer, encoding="utf-8")
        if pdf_status.err:
            return HttpResponse("Failed to generate PDF", status=500)

        filename = f"{filename or self.get_export_file_name()}.pdf"
        response = HttpResponse(pdf_buffer.getvalue(), content_type="application/pdf")
        response["Content-Disposition"] = f'attachment; filename="{filename}"'
        return response
