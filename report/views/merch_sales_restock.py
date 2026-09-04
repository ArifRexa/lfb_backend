"""Merch sales and restock report API."""

from rest_framework.response import Response

from app.utils.views import BaseModelViewSet, ExportMixin
from client.models import RestockSuggestion
from rest_framework import decorators
import pandas as pd

from django.db.models import Case, When, Sum, FloatField
from django.db.models.functions import Cast
from django.utils import timezone

from app.utils.db.functions import JSONArrayKeySum
from django.db.models import Count, Q
from django.contrib.postgres.aggregates import ArrayAgg

from report.services.merch_sales_restock import get_week_starts


MERCH_SALES_RESTOCK_EXPORT_COLUMNS = [
    "client_id",
    "client__name",
    "total_gross",
    "total_quantity_sold",
    "total_quantity_suggested",
    "total_quantity_accepted",
    "week_1_quantity_sold",
    "week_2_quantity_sold",
    "week_3_quantity_sold",
    "week_4_quantity_sold",
    "approved_restock_count",
]

MERCH_SALES_RESTOCK_EXPORT_RENAME_COLUMNS = {
    "client_id": "Client ID",
    "client__name": "Client",
    "total_gross": "Total Gross",
    "total_quantity_sold": "Quantity Sold",
    "total_quantity_suggested": "Quantity Suggested",
    "total_quantity_accepted": "Quantity Accepted",
    "week_1_quantity_sold": "Week 1 Qty Sold",
    "week_2_quantity_sold": "Week 2 Qty Sold",
    "week_3_quantity_sold": "Week 3 Qty Sold",
    "week_4_quantity_sold": "Week 4 Qty Sold",
    "approved_restock_count": "Approved Restocks",
}


class MerchSalesRestockReportViewSet(BaseModelViewSet, ExportMixin):
    queryset = RestockSuggestion.objects.all()
    http_method_names = ["get", "head", "options"]

    def get_queryset(self):
        company = self.request.query_params.get("company")
        shop = self.request.query_params.get("client")
        month = self.request.query_params.get("period")
        year = int(self.request.query_params.get("year"))

        weeks = get_week_starts(month, year)
        week_1_start = weeks["week_1_start"]
        next_month_start = weeks["next_month_start"]

        filters = {
            "client__company": company,
            "created_at__gte": week_1_start,
            "created_at__lte": next_month_start,
        }

        if shop:
            filters["client__id"] = shop

        return RestockSuggestion.objects.filter(**filters)

    @staticmethod
    def _item_metric_expressions():
        gross_expr = Cast(
            JSONArrayKeySum(
                "items",
                "gross_amount",
                output_field=FloatField(),
            ),
            output_field=FloatField(),
        )
        quantity_sold_expr = Cast(
            JSONArrayKeySum(
                "items",
                "quantity_sold",
                output_field=FloatField(),
            ),
            output_field=FloatField(),
        )
        quantity_suggested_expr = Cast(
            JSONArrayKeySum(
                "items",
                "quantity_suggested",
                output_field=FloatField(),
            ),
            output_field=FloatField(),
        )
        quantity_accepted_expr = Cast(
            JSONArrayKeySum(
                "items",
                "quantity_accepted",
                output_field=FloatField(),
            ),
            output_field=FloatField(),
        )
        return (
            gross_expr,
            quantity_sold_expr,
            quantity_suggested_expr,
            quantity_accepted_expr,
        )

    def _get_aggregated_report_queryset(self):
        weeks = get_week_starts(
            self.request.query_params.get("period"),
            int(self.request.query_params.get("year")),
        )
        week_1_start = weeks["week_1_start"]
        week_2_start = weeks["week_2_start"]
        week_3_start = weeks["week_3_start"]
        week_4_start = weeks["week_4_start"]
        next_month_start = weeks["next_month_start"]

        (
            gross_expr,
            quantity_sold_expr,
            quantity_suggested_expr,
            quantity_accepted_expr,
        ) = self._item_metric_expressions()

        return (
            self.get_queryset()
            .values("client_id", "client__name")
            .annotate(
                total_gross=Sum(gross_expr),
                total_quantity_sold=Sum(quantity_sold_expr),
                total_quantity_suggested=Sum(quantity_suggested_expr),
                total_quantity_accepted=Sum(quantity_accepted_expr),
                week_1_quantity_sold=Sum(
                    Case(
                        When(
                            created_at__gte=week_1_start,
                            created_at__lt=week_2_start,
                            then=quantity_sold_expr,
                        ),
                        default=0,
                        output_field=FloatField(),
                    )
                ),
                week_2_quantity_sold=Sum(
                    Case(
                        When(
                            created_at__gte=week_2_start,
                            created_at__lt=week_3_start,
                            then=quantity_sold_expr,
                        ),
                        default=0,
                        output_field=FloatField(),
                    )
                ),
                week_3_quantity_sold=Sum(
                    Case(
                        When(
                            created_at__gte=week_3_start,
                            created_at__lt=week_4_start,
                            then=quantity_sold_expr,
                        ),
                        default=0,
                        output_field=FloatField(),
                    )
                ),
                week_4_quantity_sold=Sum(
                    Case(
                        When(
                            created_at__gte=week_4_start,
                            created_at__lt=next_month_start,
                            then=quantity_sold_expr,
                        ),
                        default=0,
                        output_field=FloatField(),
                    )
                ),
                approved_restock_count=Count(
                    "id",
                    filter=Q(
                        status__in=[
                            "approved",
                            "client_approved",
                        ]
                    ),
                ),
                restock_suggestion_ids=ArrayAgg(
                    "id",
                    distinct=True,
                    ordering="id",
                ),
            )
        )

    def list(self, request, *args, **kwargs):
        qs = self._get_aggregated_report_queryset()
        (
            gross_expr,
            quantity_sold_expr,
            quantity_suggested_expr,
            quantity_accepted_expr,
        ) = self._item_metric_expressions()

        grand = self.get_queryset().aggregate(
            grand_total_gross=Sum(gross_expr),
            grand_total_quantity_sold=Sum(quantity_sold_expr),
            grand_total_quantity_suggested=Sum(quantity_suggested_expr),
            grand_total_quantity_accepted=Sum(quantity_accepted_expr),
        )

        return Response(
            {
                "grand_total_gross": grand["grand_total_gross"] or 0,
                "grand_total_quantity_sold": grand["grand_total_quantity_sold"] or 0,
                "grand_total_quantity_suggested": grand["grand_total_quantity_suggested"] or 0,
                "grand_total_quantity_accepted": grand["grand_total_quantity_accepted"] or 0,
                "results": qs,
            }
        )

    @decorators.action(detail=False, methods=["get"], url_path="export/xlsx")
    def export_xlsx(self, request):
        return super().export_xlsx(
            request,
            queryset=self._get_aggregated_report_queryset(),
            columns=MERCH_SALES_RESTOCK_EXPORT_COLUMNS,
            rename_columns=MERCH_SALES_RESTOCK_EXPORT_RENAME_COLUMNS,
            ordered_column=MERCH_SALES_RESTOCK_EXPORT_COLUMNS,
            filename=f"Merch Sales Restock Report {timezone.now()}",
        )

    @decorators.action(
        detail=False,
        methods=["get"],
        url_path="client-wise-product-list",
    )
    def client_wise_product_list(self, request):
        restock_objects = self.get_queryset().only("id", "items")

        ids_param = request.query_params.get("restock_suggestions_id_list")

        ids = [
            int(id.strip())
            for id in ids_param.split(",")
        ]

        if ids:
            restock_objects = restock_objects.filter(id__in=ids)

        rows = []

        for restock in restock_objects:
            for item in restock.items or []:
                rows.append(
                    {
                        "product_id": item.get("product_id"),
                        "product_name": item.get("product_name"),
                        "quantity_sold": item.get("quantity_sold") or 0,
                        "gross_amount": item.get("gross_amount") or 0,
                        "quantity_suggested": item.get(
                            "quantity_suggested"
                        ) or 0,
                        "quantity_accepted": item.get(
                            "quantity_accepted"
                        ) or 0,
                    }
                )

        if not rows:
            return Response([])

        df = pd.DataFrame(rows)

        grouped = (
            df.groupby(
                ["product_id", "product_name"],
                dropna=True,
            )
            .agg(
                {
                    "quantity_sold": "sum",
                    "gross_amount": "sum",
                    "quantity_suggested": "sum",
                    "quantity_accepted": "sum",
                }
            )
            .reset_index()
        )

        grouped["unit_price"] = (
            grouped["gross_amount"] / grouped["quantity_sold"].replace(0, pd.NA)
        ).fillna(0)

        grouped = grouped.sort_values("gross_amount", ascending=False)
        return Response(grouped.to_dict(orient="records"))
