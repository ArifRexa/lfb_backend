from django.contrib import admin
from purchase_order.models import Order, OrderItem, Vendor

admin.site.register([Vendor, OrderItem])


class OrderItemInline(admin.TabularInline):
    model = OrderItem
    extra = 1
    readonly_fields = ("amount",)


@admin.register(Order)
class OrderAdmin(admin.ModelAdmin):
    list_display = ("id", "project", "vendor", "created_at", "updated_at")
    search_fields = ("project__name", "vendor__name")
    list_filter = ("created_at", "updated_at")
    inlines = [OrderItemInline]
