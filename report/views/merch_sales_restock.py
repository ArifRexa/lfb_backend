"""Merch sales and restock report API."""

from turtle import pd

from drf_spectacular.utils import extend_schema
from rest_framework.response import Response

from app.utils.views import BaseModelViewSet
from client.models import RestockSuggestion


from datetime import timedelta

from django.db.models import Case, When, Sum, FloatField
from django.db.models.functions import Cast
from django.utils import timezone

from app.utils.db.functions import JSONArrayKeySum
from client.models import RestockSuggestion
from django.db.models import Count, Q
from django.contrib.postgres.aggregates import ArrayAgg

from report.services.merch_sales_restock import get_week_starts
class MerchSalesRestockReportViewSet(BaseModelViewSet):
    """Sold and suggested restock quantities by store, with products nested."""
    pass
    # serializer_class = MerchSalesRestockResponseSerializer
    # http_method_names = ["get", "head", "options"]
    # pagination_class = None
    # queryset = RestockSuggestion.objects.none()

    # @extend_schema(
    #     parameters=[MerchSalesRestockQuerySerializer],
    #     responses=MerchSalesRestockResponseSerializer,
    # )

class MerchSalesRestockReportViewSet(BaseModelViewSet):
    """Sold and suggested restock quantities by store."""

    def list(self, request, *args, **kwargs):

        company = request.query_params.get("company")
        shop = request.query_params.get("client")

        month = request.query_params.get("period")
        year = request.query_params.get("year")

        # Convert year to integer
        year = int(year)

        # Get week boundaries
        weeks = get_week_starts(month, year)

        week_1_start = weeks["week_1_start"]
        week_2_start = weeks["week_2_start"]
        week_3_start = weeks["week_3_start"]
        week_4_start = weeks["week_4_start"]
        next_month_start = weeks["next_month_start"]



        # =========================================================
        # REUSABLE EXPRESSIONS
        # =========================================================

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

        # =========================================================
        # QUERYSET
        # =========================================================

        qs = (
            RestockSuggestion.objects
            .filter(
                client__company=company,
                created_at__gte=week_1_start,
                created_at__lte=next_month_start,
                client__id=shop if shop else None,

            )
            .values(
                "client_id",
                "client__name",
            )
            .annotate(

                # =================================================
                # TOTALS
                # =================================================

                

           
                total_gross=Sum(
                    gross_expr,
                ),
                total_quantity_sold=Sum(
                    quantity_sold_expr,
                ),
                total_quantity_suggested=Sum(
                    quantity_suggested_expr,
                ),
                total_quantity_accepted=Sum(
                    quantity_accepted_expr,
                ),
                # =================================================
                # WEEK 1
                #
                # June 1 <= created_at < June 8
                # =================================================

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

                # =================================================
                # WEEK 2
                #
                # June 8 <= created_at < June 15
                # =================================================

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

                # =================================================
                # WEEK 3
                #
                # June 15 <= created_at < June 22
                # =================================================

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

                # =================================================
                # WEEK 4
                #
                # June 22 <= created_at < July 1
                # =================================================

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

                # =================================================
                # APPROVED RESTOCK COUNT
                # =================================================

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

        return Response(qs)

    