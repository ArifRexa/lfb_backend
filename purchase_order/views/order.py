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
        .prefetch_related("items", "vendor_services", "vendor_services__vendor_service")
        .all()
    )
    serializer_class = OrderSerializer
    filterset_class = OrderFilterSet
    action_serializers = {"receive_shipment": OrderReceiveShipmentSerializer}

    @decorators.action(
        methods=["put"],
        detail=True,
        url_path="receive-shipment",
    )
    def receive_shipment(
        self,
        request,
        pk,
    ):
        order = self.get_object()
        serializer = self.get_serializer(instance=order, data=request.data)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        order_serializer = OrderSerializer(
            order, context=self.get_serializer_context()
        )
        return response.Response(order_serializer.data)
