from django.db.models import Q
from django_filters import rest_framework as dj_filters

from app.utils.filters import BaseModelFilterSet
from purchase_order.constants import OrderStatusChoices
from purchase_order.models import OrderVendorService, Vendor
from purchase_order.models.order import Order
from purchase_order.models.receive_shipment import ReceiveShipmentItem
from purchase_order.models.vendor import VendorService


class VendorServiceFilterSet(BaseModelFilterSet):
    class Meta:
        model = VendorService
        fields = {
            "vendor": ["exact"],
            "is_active": ["exact"],
        }


class OrderFilterSet(BaseModelFilterSet):
    customer_order = dj_filters.NumberFilter(method="filter_customer_order")
    order_date = dj_filters.DateFromToRangeFilter(field_name="order_date")
    due_date = dj_filters.DateFromToRangeFilter(field_name="due_date")
    status = dj_filters.MultipleChoiceFilter(choices=OrderStatusChoices.choices)

    class Meta:
        model = Order
        fields = [
            "vendor",
        ]

    def filter_customer_order(self, queryset, name, value):
        """POs linked to a customer order through vendor services or order items."""
        return queryset.filter(
            Q(vendor_services__customer_order=value)
            | Q(vendor_services__client_order_item__order=value)
            | Q(items__client_order_item__order=value)
        ).distinct()


class VendorFilterSet(BaseModelFilterSet):
    class Meta:
        model = Vendor
        fields = ["vendor_type", "is_active"]


class OrderVendorServiceFilterSet(BaseModelFilterSet):
    class Meta:
        model = OrderVendorService
        fields = ["id", "project"]


class ReceiveShipmentItemFilterSet(BaseModelFilterSet):
    customer_orders = dj_filters.BaseCSVFilter(
        field_name="purchase_order_item__client_order_item__order",
        lookup_expr="in",
    )

    class Meta:
        model = ReceiveShipmentItem
        fields = ["customer_orders"]
