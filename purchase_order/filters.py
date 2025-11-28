from app.utils.filters import BaseModelFilterSet
from purchase_order.models.vendor import VendorService


class VendorServiceFilterSet(BaseModelFilterSet):
    class Meta:
        model = VendorService
        fields = {
            "vendor": ["exact"],
            "is_active": ["exact"],
        }
