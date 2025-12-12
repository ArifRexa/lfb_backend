from django.contrib import admin
from purchase_order.models import Order, OrderItem, Vendor, OrderVendorService
from purchase_order.models.vendor import VendorService, VendorServicePricing

admin.site.register([Vendor, OrderItem])


class OrderItemInline(admin.TabularInline):
    model = OrderItem
    extra = 1
    readonly_fields = ("amount",)


class OrderVendorServiceInline(admin.TabularInline):
    model = OrderVendorService
    extra = 1
    readonly_fields = ("amount",)


class VendorServicePricingInline(admin.TabularInline):
    model = VendorServicePricing
    extra = 1


@admin.register(VendorService)
class VendorServiceAdmin(admin.ModelAdmin):
    list_display = ("name", "vendor")
    search_fields = ("name", "vendor__name")
    list_filter = ("vendor",)
    inlines = [VendorServicePricingInline]


@admin.register(Order)
class OrderAdmin(admin.ModelAdmin):
    list_display = ("id", "project", "vendor", "created_at", "updated_at")
    search_fields = ("project__name", "vendor__name")
    list_filter = ("created_at", "updated_at")
    inlines = [OrderVendorServiceInline, OrderItemInline]
