from app.utils.views import BaseModelViewSet
from purchase_order.models import ReceiveShipment
from purchase_order.serializers.receive_shipment import ReceiveShipmentSerializer


class ReceiveShipmentViewSet(BaseModelViewSet):
    queryset = ReceiveShipment.objects.all()
    serializer_class = ReceiveShipmentSerializer
