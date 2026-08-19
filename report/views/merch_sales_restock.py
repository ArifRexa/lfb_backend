"""Merch sales and restock report API."""

from drf_spectacular.utils import extend_schema
from rest_framework.response import Response

from app.utils.views import BaseModelViewSet
from client.models import RestockSuggestion
from report.serializers.merch_sales_restock import (
    MerchSalesRestockQuerySerializer,
    MerchSalesRestockResponseSerializer,
)
from report.services.merch_sales_restock import build_merch_sales_restock_report


class MerchSalesRestockReportViewSet(BaseModelViewSet):
    """Sold and suggested restock quantities by store, with products nested."""

    serializer_class = MerchSalesRestockResponseSerializer
    http_method_names = ["get", "head", "options"]
    pagination_class = None
    queryset = RestockSuggestion.objects.none()

    @extend_schema(
        parameters=[MerchSalesRestockQuerySerializer],
        responses=MerchSalesRestockResponseSerializer,
    )
    def list(self, request, *args, **kwargs):
        query = MerchSalesRestockQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        payload = build_merch_sales_restock_report(
            company=query.validated_data["company"],
            date_from=query.validated_data["date_from"],
            date_to=query.validated_data["date_to"],
            store_ids=query.validated_data["store_ids"],
            product_ids=query.validated_data["product_ids"],
            period=query.validated_data["resolved_period"],
        )
        serializer = self.get_serializer(payload)
        return Response(serializer.data)
