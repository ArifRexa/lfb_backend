from app.utils.filters import BaseModelFilterSet
from purchase_order.models import OrderVendorService, Vendor
from purchase_order.models.vendor import VendorService
from purchase_order.models.order import Order


class VendorServiceFilterSet(BaseModelFilterSet):
    class Meta:
        model = VendorService
        fields = {
            "vendor": ["exact"],
            "is_active": ["exact"],
        }


class OrderFilterSet(BaseModelFilterSet):
    class Meta:
        model = Order
        fields = [
            # "client",
            # "project",
            "vendor",
        ]


class VendorFilterSet(BaseModelFilterSet):
    class Meta:
        model = Vendor
        fields = ["vendor_type"]


class OrderVendorServiceFilterSet(BaseModelFilterSet):
    class Meta:
        model = OrderVendorService
        fields = ['id', 'project']
