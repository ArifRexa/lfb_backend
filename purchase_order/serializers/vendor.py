from app.utils.serializers import BaseModelSerializer
from purchase_order.models import Vendor


class VendorSerializer(BaseModelSerializer):
    class Meta:
        model = Vendor
        fields = "__all__"
