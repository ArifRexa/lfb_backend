from app.utils.views import BaseModelViewSet
from purchase_order.models import Vendor
from purchase_order.serializers import VendorSerializer


class VendorViewSet(BaseModelViewSet):
    queryset = Vendor.objects.all()
    serializer_class = VendorSerializer
    search_fields = ["name", "email", "phone_number", "tax_id"]
