from django.db.models import Count, Exists, F, OuterRef
from django.db.models.functions import JSONObject
from django.shortcuts import get_object_or_404
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import decorators

from app.utils.views import BaseModelViewSet
from purchase_order.filters import OrderFilterSet, ReceiveShipmentItemFilterSet
from purchase_order.models import Order, OrderItem, ReceiveShipment
from purchase_order.models.receive_shipment import ReceiveShipmentItem
from purchase_order.serializers.receive_shipment import (
    ReceiveShipmentItemSerializer,
    ReceiveShipmentPOItemSerializer,
    ReceiveShipmentPOSerializer,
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

    @decorators.action(
        detail=False,
        methods=["get"],
        url_path="purchase-orders",
        filterset_class=OrderFilterSet,
    )
    def list_purchase_orders(self, request):
        qs = self.filter_queryset(
            Order.objects.annotate(
                has_receive_shipments=Exists(
                    ReceiveShipment.objects.filter(
                        purchase_order=OuterRef("pk"),
                    )
                ),
                _vendor=JSONObject(
                    id=F("vendor__id"),
                    name=F("vendor__name"),
                    vendor_type=F("vendor__vendor_type"),
                ),
                count_items=Count("items"),
            )
        )
        page = self.paginate_queryset(qs)
        serializer = ReceiveShipmentPOSerializer(page, many=True)
        return self.get_paginated_response(serializer.data)

    @decorators.action(
        detail=False,
        methods=["get"],
        url_path=r"purchase-orders/(?P<purchase_order_id>\d+)/items",
    )
    def list_purchase_orders_items(self, request, purchase_order_id=None):

        qs = (
            OrderItem.objects.filter(order_id=purchase_order_id)
            .select_related("product")
            .prefetch_related("inventory_reservations")
        )

        page = self.paginate_queryset(qs)
        serializer = ReceiveShipmentPOItemSerializer(page, many=True)
        return self.get_paginated_response(serializer.data)
