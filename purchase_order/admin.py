from django.contrib import admin
from purchase_order.models import Order, OrderItem, Vendor, OrderVendorService
from purchase_order.models.vendor import VendorService, VendorServicePricing


@admin.register(Vendor)
class VendorAdmin(admin.ModelAdmin):
    list_display = ("id", "name", "email", "phone_number", "vendor_type")
    search_fields = ("name", "email", "phone_number")


class OrderItemInline(admin.TabularInline):
    model = OrderItem
    extra = 0
    autocomplete_fields = ["product", "client", "client_order_item"]

    def get_queryset(self, request):
        qs = super().get_queryset(request)
        return qs.select_related("product", "client", "client_order_item")


class OrderVendorServiceInline(admin.TabularInline):
    model = OrderVendorService
    extra = 0
    autocomplete_fields = ["vendor_service"]

    def get_queryset(self, request):
        qs = super().get_queryset(request)
        return qs.select_related("vendor_service")


class VendorServicePricingInline(admin.TabularInline):
    model = VendorServicePricing
    extra = 0


@admin.register(VendorService)
class VendorServiceAdmin(admin.ModelAdmin):
    list_display = ("name", "vendor")
    search_fields = ("name", "vendor__name")
    list_filter = ("vendor",)
    inlines = [VendorServicePricingInline]


@admin.register(OrderItem)
class OrderItemAdmin(admin.ModelAdmin):
    list_display = ("id", "order", "product", "quantity", "received_quantity")
    search_fields = ("order__code", "product__name", "product__sku")
    autocomplete_fields = ["product", "client", "client_order_item", "order"]
    list_select_related = ["order", "product", "client"]


@admin.register(Order)
class OrderAdmin(admin.ModelAdmin):
    list_display = ("id", "code", "vendor", "created_at", "updated_at")
    search_fields = ("code", "vendor__name")
    list_filter = ("created_at", "updated_at")
    autocomplete_fields = ["vendor", "sale_order"]
    inlines = [OrderVendorServiceInline, OrderItemInline]

    def get_queryset(self, request):
        qs = super().get_queryset(request)
        return qs.select_related("vendor")


@admin.register(OrderVendorService)
class OrderVendorServiceAdmin(admin.ModelAdmin):
    list_display = ("id", "order", "vendor_service")
    search_fields = ("order__code", "vendor_service__name")
    autocomplete_fields = ["order", "vendor_service"]
