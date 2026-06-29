from django.contrib import admin

from client.models import BrandKit, ClientProfile, ClientStore, Order, OrderItem

admin.site.register([BrandKit])


@admin.register(ClientStore)
class ClientStoreAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "store_name",
        "client_name",
        "client_email",
        "updated_at",
    )
    search_fields = ("store_name", "client__name", "client__email")
    autocomplete_fields = ["client"]
    list_select_related = ["client"]
    ordering = ["store_name"]

    @admin.display(description="Client name", ordering="client__name")
    def client_name(self, obj):
        return obj.client.name

    @admin.display(description="Client email", ordering="client__email")
    def client_email(self, obj):
        return obj.client.email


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
