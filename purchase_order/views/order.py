from rest_framework import decorators
from purchase_order.filters import OrderFilterSet
from app.utils.views import BaseModelViewSet
from purchase_order.models import Order
from purchase_order.serializers import OrderSerializer
from purchase_order.serializers.order import OrderReceiveShipmentSerializer
from rest_framework import response


class OrderViewSet(BaseModelViewSet):
    queryset = (
        Order.objects.select_related("client", "vendor", "project")
        .prefetch_related(
            "items",
            "items__product__parent",
            "items__product__inventory_locations__location",
            "items__client",
            "items__client_order",
            "vendor_services",
            "vendor_services__vendor_service",
        )
        .all()
    )
    serializer_class = OrderSerializer
    filterset_class = OrderFilterSet
    action_serializers = {"receive_shipment": OrderReceiveShipmentSerializer}

    @decorators.action(methods=["post"], detail=False, url_path="receive-shipment")
    def receive_shipment(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return response.Response({"message": "Shipment Received!"})

    @decorators.action(methods=["get"], detail=False, url_path="generate-code")
    def generate_code(self, request, *args, **kwargs):
        """
        generate a PO tracking number
        """
        return response.Response({"code": Order.generate_code()})
