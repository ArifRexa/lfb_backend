from django.contrib import admin

from client.models import BrandKit, ClientProfile, Order, OrderItem

admin.site.register([BrandKit])


class OrderItemInline(admin.TabularInline):
    model = OrderItem
    extra = 1


@admin.register(ClientProfile)
class ClientProfileAdmin(admin.ModelAdmin):
    list_display = ("user", "company_name", "email")
    search_fields = ("user__username", "company_name", "email")


@admin.register(Order)
class OrderAdmin(admin.ModelAdmin):
    inlines = [OrderItemInline]
    readonly_fields = ["pending_at", "confirmed_at", "delivered_at"]
