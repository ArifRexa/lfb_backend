from purchase_order.filters import OrderFilterSet
from app.utils.views import BaseModelViewSet
from purchase_order.models import Order
from purchase_order.serializers import OrderSerializer


class OrderViewSet(BaseModelViewSet):
    queryset = (
        Order.objects.select_related("client", "vendor", "project")
        .prefetch_related("items", "vendor_services", "vendor_services__vendor_service")
        .all()
    )
    serializer_class = OrderSerializer
    filterset_class = OrderFilterSet
