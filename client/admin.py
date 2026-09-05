from django.contrib import admin

from client.models import (
    BrandKit,
    ClientMembership,
    ClientProfile,
    Company,
    Order,
    OrderItem,
    RestockSuggestion,
    RestockSuggestionItem,
)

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


@admin.register(ClientMembership)
class ClientMembershipAdmin(admin.ModelAdmin):
    list_display = ("user", "client", "role", "invited_by", "is_active", "created_at")
    list_filter = ("role", "is_active", "created_at")
    search_fields = (
        "user__name",
        "user__email",
        "client__company_name",
        "client__user__name",
        "client__user__email",
    )
    autocomplete_fields = ("user", "client", "invited_by")
    list_select_related = ("user", "client", "client__user", "invited_by")


@admin.register(Order)
class OrderAdmin(admin.ModelAdmin):
    list_display = ("id", "client", "status", "created_at")
    search_fields = ("id", "client__name", "client__email")
    list_filter = ("status", "created_at", "client__company")
    autocomplete_fields = ["client", "task"]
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


class RestockSuggestionItemInline(admin.TabularInline):
    model = RestockSuggestionItem
    extra = 0
    raw_id_fields = ["product"]
    fields = (
        "ordering",
        "product",
        "product_name",
        "toast_product_identifier",
        "quantity_sold",
        "quantity_suggested",
        "quantity_accepted",
        "is_active",
        "reject_reason",
    )


@admin.register(RestockSuggestion)
class RestockSuggestionAdmin(admin.ModelAdmin):
    search_fields = ("id", "client__name", "client__email")
    list_select_related = ["client"]
    inlines = [RestockSuggestionItemInline]


@admin.register(RestockSuggestionItem)
class RestockSuggestionItemAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "restock_suggestion",
        "product",
        "product_name",
        "quantity_suggested",
        "quantity_accepted",
        "is_active",
        "reject_reason",
        "ordering",
    )
    list_filter = ("is_active", "reject_reason")
    search_fields = (
        "product_name",
        "toast_product_identifier",
        "product__sku",
        "restock_suggestion__id",
    )
    raw_id_fields = ("restock_suggestion", "product")
    list_select_related = ("restock_suggestion", "product")


@admin.register(Company)
class CompanyAdmin(admin.ModelAdmin):
    list_display = ("id", "name")
    search_fields = ("id", "name")
