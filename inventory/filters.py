import re

from django.db.models import F, Q
from django.db.models.expressions import RawSQL
from django_filters import filters

from app.utils.filters import BaseModelFilterSet
from inventory.models import (
    FinishedProduct,
    FinishedProductService,
    InventoryLocation,
    InventoryReservation,
    Product,
    ShopifyLocation,
)


class ProductFilterSet(BaseModelFilterSet):
    client = filters.BaseCSVFilter(method="filter_client")
    is_low_stock = filters.BooleanFilter(method="filter_is_low_stock")
    is_global = filters.BooleanFilter(method="filter_is_global")
    has_stock = filters.BooleanFilter(method="filter_has_stock")

    def filter_has_stock(self, queryset, name, value):
        if value is None:
            return queryset
        if value:
            return queryset.filter(available_quantity__gt=0)
        return queryset.filter(available_quantity__lte=0)

    def filter_client(self, queryset, name, value):
        if not value:
            return queryset
        if not isinstance(value, (list, tuple)):
            value = [value]
        is_global_param = self.form.cleaned_data.get("is_global")
        if is_global_param:
            return queryset.filter(Q(client__in=value) | Q(client__isnull=True))
        return queryset.filter(client__in=value)

    def filter_is_global(self, queryset, name, value):
        client_value = self.form.cleaned_data.get("client")
        # If a client filter is present, defer to filter_client to handle "global + client" union
        if client_value is not None and value:
            return queryset
        if value:
            return queryset.filter(client__isnull=True)
        elif value is False:
            return queryset.filter(client__isnull=False)
        return queryset

    def filter_is_low_stock(self, queryset, name, value):
        if value is True:
            return queryset.filter(
                Q(aggregated_total_quantity__lte=F("alert_on_quantity"))
            )  # returns only the low stock items
        elif value is False:
            return queryset.filter(
                Q(aggregated_total_quantity__gt=F("alert_on_quantity"))
            )  # returns only the non-low stock items
        return queryset

    class Meta:
        model = Product
        fields = [
            "client",
            "is_low_stock",
            "is_global",
            "supplier",
            "brand",
            "category",
            "has_stock",
            "name",
            "color",
        ]


class ProductVariantFilterSet(BaseModelFilterSet):
    name = filters.CharFilter(field_name="name", lookup_expr="icontains")
    sku = filters.CharFilter(field_name="sku", lookup_expr="icontains")
    colors = filters.CharFilter(method="filter_colors")

    def filter_colors(self, queryset, name, value):
        if not value:
            return queryset
        # Support both comma-separated and space-separated values:
        # "black,red", "black red", or mixed forms.
        colors = [
            item.strip().lower() for item in re.split(r"[,\s]+", value) if item.strip()
        ]
        if not colors:
            return queryset
        table_name = queryset.model._meta.db_table
        return queryset.annotate(
            has_color=RawSQL(
                f'EXISTS (SELECT 1 FROM unnest("{table_name}"."colors") c WHERE lower(c) = ANY(%s))',
                (colors,),
            )
        ).filter(has_color=True)

    class Meta:
        model = Product
        fields = ["name", "sku", "colors"]


class FinishedProductFilterSet(BaseModelFilterSet):
    def filter_client(self, queryset, name, value):
        if value:
            # either the item belongs to the  client or the any of the company's products
            return queryset.filter(Q(client=value) | Q(company__users=value))

    client = filters.NumberFilter(method="filter_client")
    has_stock = filters.BooleanFilter(method="filter_has_stock")

    def filter_has_stock(self, queryset, name, value):
        if value is None:
            return queryset
        if value:
            return queryset.filter(available_quantity__gt=0)
        return queryset.filter(available_quantity__lte=0)

    class Meta:
        model = FinishedProduct
        fields = ["parent", "client", "is_active", "company"]


class FinishedProductServiceFilterSet(BaseModelFilterSet):
    product = filters.BaseCSVFilter(field_name="product", lookup_expr="in")
    service = filters.BaseCSVFilter(field_name="service", lookup_expr="in")
    is_active = filters.BooleanFilter()

    class Meta:
        model = FinishedProductService
        fields = ["product", "service", "is_active"]


class InventoryLocationFilterSet(BaseModelFilterSet):
    class Meta:
        model = InventoryLocation
        fields = ["product"]


class InventoryReservationFilterSet(BaseModelFilterSet):
    location = filters.NumberFilter(field_name="inventory_location__location")
    client = filters.NumberFilter(field_name="inventory_location__client")
    customer_order = filters.NumberFilter(field_name="customer_order_item__order")
    purchase_order = filters.NumberFilter(field_name="purchase_order_item__order")
    restock_suggestion = filters.NumberFilter(
        field_name="restock_suggestion_item__restock_suggestion"
    )
    source_type = filters.CharFilter(method="filter_source_type")

    def filter_source_type(self, queryset, name, value):
        if not value:
            return queryset
        if value not in InventoryReservation.SOURCE_FIELDS:
            return queryset.none()
        return queryset.filter(**{f"{value}__isnull": False})

    class Meta:
        model = InventoryReservation
        fields = [
            "product",
            "inventory_location",
            "location",
            "client",
            "kind",
            "status",
            "source_type",
            "restock_suggestion_item",
            "restock_suggestion",
            "customer_order_item",
            "purchase_order_item",
            "customer_order",
            "purchase_order",
        ]


class ShopifyLocationFilterSet(BaseModelFilterSet):
    name = filters.CharFilter(lookup_expr="icontains")
    shopify_location_id = filters.CharFilter(lookup_expr="iexact")
    store_code = filters.CharFilter(
        field_name="company__shopify_store_code", lookup_expr="iexact"
    )
    last_sync_at = filters.DateFromToRangeFilter()

    class Meta:
        model = ShopifyLocation
        fields = [
            "company",
            "name",
            "shopify_location_id",
            "store_code",
            "is_active",
            "last_sync_at",
        ]
