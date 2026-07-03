from django.contrib import admin

from client.models import BrandKit, ClientProfile, Order, OrderItem, RestockSuggestion

admin.site.register([BrandKit])


class OrderItemInline(admin.TabularInline):
    model = OrderItem
    extra = 0
    autocomplete_fields = ["product"]

    def get_queryset(self, request):
        qs = super().get_queryset(request)
        return qs.select_related("product", "order")


@admin.register(ClientProfile)
class ClientProfileAdmin(admin.ModelAdmin):
    list_display = ("user", "company_name", "email")
    search_fields = ("user__username", "company_name", "email")


@admin.register(Order)
class OrderAdmin(admin.ModelAdmin):
    list_display = ("id", "client", "status", "created_at")
    search_fields = ("id", "client__name", "client__email")
    list_filter = ("status", "created_at")
    autocomplete_fields = ["client"]
    list_select_related = ["client"]
    inlines = [OrderItemInline]
    readonly_fields = ["pending_at", "confirmed_at", "delivered_at"]

    def get_queryset(self, request):
        qs = super().get_queryset(request)
        return qs.select_related("client")


@admin.register(OrderItem)
class OrderItemAdmin(admin.ModelAdmin):
    list_display = ("id", "order", "product", "quantity", "status")
    search_fields = ("id", "order__id", "product__name", "product__sku")
    list_filter = ("status",)
    autocomplete_fields = ["order", "product"]
    list_select_related = ["order", "product"]


@admin.register(RestockSuggestion)
class RestockSuggestionAdmin(admin.ModelAdmin):
    list_display = ("id", "client", "status", "requested_at", "reviewed_at")
    search_fields = ("id", "client__name", "client__email")
    list_filter = ("status", "requested_at")
    list_select_related = ["client"]
    readonly_fields = (
        "requested_at",
        "reviewed_at",
        "approved_at",
        "rejected_at",
        "email_sent_at",
    )
