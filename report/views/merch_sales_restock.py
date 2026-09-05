"""Merch sales and restock report API."""

import pandas as pd
from django.contrib.postgres.aggregates import ArrayAgg
from django.db.models import Case, Count, F, FloatField, Q, Sum, Value, When
from django.db.models.functions import Cast, Coalesce
from rest_framework import decorators
from rest_framework.response import Response

from app.utils.views import BaseModelViewSet
from client.models import RestockSuggestion, RestockSuggestionItem
from report.services.merch_sales_restock import get_week_starts


def _item_sum(field: str):
    """Sum of an item column across the ``items`` join, as float."""
    return Coalesce(
        Sum(Cast(F(f"items__{field}"), output_field=FloatField())),
        Value(0.0),
        output_field=FloatField(),
    )


def _item_sum_between(field: str, start, end):
    return Coalesce(
        Sum(
            Case(
                When(
                    created_at__gte=start,
                    created_at__lt=end,
                    then=Cast(F(f"items__{field}"), output_field=FloatField()),
                ),
                default=Value(0.0),
                output_field=FloatField(),
            )
        ),
        Value(0.0),
        output_field=FloatField(),
    )


class MerchSalesRestockReportViewSet(BaseModelViewSet):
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

    def list(self, request, *args, **kwargs):
        weeks = get_week_starts(
            request.query_params.get("period"),
            int(request.query_params.get("year")),
        )

        week_1_start = weeks["week_1_start"]
        week_2_start = weeks["week_2_start"]
        week_3_start = weeks["week_3_start"]
        week_4_start = weeks["week_4_start"]
        next_month_start = weeks["next_month_start"]

        # Aggregates run over the RestockSuggestion -> items join, so counts and
        # id lists use distinct=True to survive the row fan-out.
        qs = (
            self.get_queryset()
            .values("client_id", "client__name")
            .annotate(
                total_gross=_item_sum("gross_amount"),
                total_quantity_sold=_item_sum("quantity_sold"),
                total_quantity_suggested=_item_sum("quantity_suggested"),
                total_quantity_accepted=_item_sum("quantity_accepted"),
                week_1_quantity_sold=_item_sum_between(
                    "quantity_sold", week_1_start, week_2_start
                ),
                week_2_quantity_sold=_item_sum_between(
                    "quantity_sold", week_2_start, week_3_start
                ),
                week_3_quantity_sold=_item_sum_between(
                    "quantity_sold", week_3_start, week_4_start
                ),
                week_4_quantity_sold=_item_sum_between(
                    "quantity_sold", week_4_start, next_month_start
                ),
                approved_restock_count=Count(
                    "id",
                    distinct=True,
                    filter=Q(status__in=["approved", "client_approved"]),
                ),
                restock_suggestion_ids=ArrayAgg(
                    "id",
                    distinct=True,
                    ordering="id",
                ),
            )
            .order_by("client__name", "client_id")
        )

        grand = self.get_queryset().aggregate(
            grand_total_gross=_item_sum("gross_amount"),
            grand_total_quantity_sold=_item_sum("quantity_sold"),
            grand_total_quantity_suggested=_item_sum("quantity_suggested"),
            grand_total_quantity_accepted=_item_sum("quantity_accepted"),
        )

        return Response(
            {
                "grand_total_gross": grand["grand_total_gross"] or 0,
                "grand_total_quantity_sold": grand["grand_total_quantity_sold"] or 0,
                "grand_total_quantity_suggested": grand["grand_total_quantity_suggested"]
                or 0,
                "grand_total_quantity_accepted": grand["grand_total_quantity_accepted"]
                or 0,
                "results": list(qs),
            }
        )

    @decorators.action(
        detail=False,
        methods=["get"],
        url_path="client-wise-product-list",
    )
    def client_wise_product_list(self, request):
        suggestion_ids = self.get_queryset().values("id")

        ids_param = request.query_params.get("restock_suggestions_id_list")
        ids = [
            int(value.strip())
            for value in (ids_param or "").split(",")
            if value.strip()
        ]

        items = RestockSuggestionItem.objects.filter(
            restock_suggestion__in=suggestion_ids
        )
        if ids:
            items = items.filter(restock_suggestion_id__in=ids)

        rows = list(
            items.values("product_id", "product_name").annotate(
                quantity_sold=Coalesce(Sum("quantity_sold"), Value(0)),
                gross_amount=Coalesce(
                    Sum(Cast(F("gross_amount"), output_field=FloatField())),
                    Value(0.0),
                    output_field=FloatField(),
                ),
                quantity_suggested=Coalesce(Sum("quantity_suggested"), Value(0)),
                quantity_accepted=Coalesce(Sum("quantity_accepted"), Value(0)),
            )
        )
        if not rows:
            return Response([])

        df = pd.DataFrame(rows)
        # Match the previous JSON-based grouping, which dropped rows without a product.
        df = df.dropna(subset=["product_id"])
        if df.empty:
            return Response([])

        grouped = (
            df.groupby(["product_id", "product_name"], dropna=True)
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
