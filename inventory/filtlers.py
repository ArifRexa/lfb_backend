from django.db.models import F, Q
from django_filters import filters
from app.utils.filters import BaseModelFilterSet
from inventory.models import InventoryLocation, Product, StockMovement


class ProductFilterSet(BaseModelFilterSet):
    is_low_stock = filters.BooleanFilter(method="filter_is_low_stock")

    def filter_is_low_stock(self, queryset, name, value):
        if value is True:
            return queryset.filter(
                Q(quantity__lte=F("alert_on_quantity"))
            )  # returns only the low stock items
        elif value is False:
            return queryset.filter(
                Q(quantity__gt=F("alert_on_quantity"))
            )  # returns only the non-low stock items
        return queryset

    class Meta:
        model = Product
        fields = ["client", "is_low_stock"]


class InventoryLocationFilterSet(BaseModelFilterSet):
    class Meta:
        model = InventoryLocation
        fields = ["product"]


class StockMovementFilterSet(BaseModelFilterSet):
    product = filters.NumberFilter(method="filter_product")

    def filter_product(self, queryset, name, value):
        if value:
            return queryset.filter(Q(product=value) | Q(product__parent=value))

    class Meta:
        model = StockMovement
        fields = ["product"]
