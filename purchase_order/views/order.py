from app.utils.views import BaseModelViewSet
from purchase_order.models import Order
from purchase_order.serializers import OrderSerializer


class OrderViewSet(BaseModelViewSet):
    queryset = Order.objects.all()
    serializer_class = OrderSerializer
