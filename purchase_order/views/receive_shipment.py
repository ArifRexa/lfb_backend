from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import decorators

from app.utils.views import BaseModelViewSet
from purchase_order.filters import ReceiveShipmentItemFilterSet
from purchase_order.models import ReceiveShipment
from purchase_order.models.receive_shipment import ReceiveShipmentItem
from purchase_order.serializers.receive_shipment import (
    ReceiveShipmentItemSerializer,
    ReceiveShipmentSerializer,
)


class ReceiveShipmentViewSet(BaseModelViewSet):
    queryset = ReceiveShipment.objects.all()
    serializer_class = ReceiveShipmentSerializer

    @extend_schema(
        parameters=[
            OpenApiParameter(
                name="customer_orders",
                type=OpenApiTypes.STR,
                location=OpenApiParameter.QUERY,
                required=False,
                description=(
                    "Filter by one or more customer order IDs. "
                    "Use CSV for multiple values, e.g. 1,2,3."
                ),
            ),
        ],
        responses=ReceiveShipmentItemSerializer(many=True),
    )
    @decorators.action(detail=False, methods=["get"], url_path="items")
    def list_items(self, request):
        qs = ReceiveShipmentItemFilterSet(
            data=request.GET,
            request=request,
            queryset=ReceiveShipmentItem.objects.all(),
        ).qs
        page = self.paginate_queryset(qs)
        serializer = ReceiveShipmentItemSerializer(page, many=True)
        return self.get_paginated_response(serializer.data)
