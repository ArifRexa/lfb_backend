from django.contrib import admin
from django.urls import reverse
from django.utils.html import format_html
from inventory.models import (
    InventoryLocation,
    InventoryReservation,
    Location,
    Product,
    StockMovement,
)

admin.site.register(Location)


class InventoryLocationInline(admin.TabularInline):
    model = InventoryLocation
    extra = 0
    raw_id_fields = ["location"]

    def get_queryset(self, request):
        """Optimize inline queryset with select_related for location."""
        qs = super().get_queryset(request)
        return qs.select_related("location")


@admin.register(Product)
class ProductAdmin(admin.ModelAdmin):
    inlines = [InventoryLocationInline]
    list_display = ["id", "name", "parent", "sku", "category", "view_variants_button"]
    list_select_related = ["parent", "client", "supplier"]
    search_fields = ["name", "sku", "category", "brand"]
    list_filter = ["category", "brand"]
    raw_id_fields = ["parent", "client", "supplier"]
    readonly_fields = ["view_variants_link"]

    def get_queryset(self, request):
        """Optimize queryset with prefetch_related for inventory_locations."""
        qs = super().get_queryset(request)
        return qs.select_related("parent", "client", "supplier").prefetch_related(
            "inventory_locations__location", "variants"
        )

    def view_variants_button(self, obj):
        """Display a button in list view to see child products."""
        if obj.parent_id is not None:
            # This is a variant, not a parent
            return "-"

        count = obj.variants.count()
        if count == 0:
            return "No variants"

        url = reverse("admin:inventory_product_changelist") + f"?parent__id__exact={obj.id}"
        return format_html(
            '<a class="button" href="{}" style="padding: 5px 10px; background: #417690; color: white; border-radius: 4px; text-decoration: none;">View {} Variants</a>',
            url,
            count
        )

    view_variants_button.short_description = "Variants"

    def view_variants_link(self, obj):
        """Display a link in detail view to see child products."""
        if obj.parent_id is not None:
            # This is a variant, show link to parent
            if obj.parent:
                parent_url = reverse("admin:inventory_product_change", args=[obj.parent.id])
                return format_html(
                    '<a href="{}" style="font-size: 14px; font-weight: bold;">View Parent Product: {}</a>',
                    parent_url,
                    obj.parent.name
                )
            return "No parent"

        if not obj.pk:
            return "Save the product first to manage variants"

        count = obj.variants.count()
        if count == 0:
            return format_html(
                '<p style="color: #666;">No variants yet. Create child products with this product as parent.</p>'
            )

        url = reverse("admin:inventory_product_changelist") + f"?parent__id__exact={obj.id}"
        return format_html(
            '<a href="{}" class="button" style="padding: 8px 15px; background: #417690; color: white; border-radius: 4px; text-decoration: none; display: inline-block; margin-top: 5px;">View All {} Variants →</a>',
            url,
            count
        )

    view_variants_link.short_description = "Product Variants"


@admin.register(StockMovement)
class StockMovementAdmin(admin.ModelAdmin):
    list_display = (
        "product",
        "movement_type",
        "quantity_delta",
        "source",
        "performed_at",
        "staff",
    )
    list_filter = ("movement_type", "source")
    search_fields = ("product__name", "product__sku", "note")


@admin.register(InventoryLocation)
class InventoryLocationAdmin(admin.ModelAdmin):
    list_display = (
        "product",
        "location",
        "quantity",
        "quantity_reserved",
        "quantity_incoming",
        "shopify_integration",
    )
    readonly_fields = ("quantity_reserved", "quantity_incoming")


@admin.register(InventoryReservation)
class InventoryReservationAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "product",
        "inventory_location",
        "kind",
        "quantity",
        "status",
        "restock_suggestion_item",
        "customer_order_item",
        "purchase_order_item",
        "created_at",
    )
    list_filter = ("kind", "status")
    search_fields = ("product__name", "product__sku", "note")
    raw_id_fields = (
        "inventory_location",
        "product",
        "restock_suggestion_item",
        "customer_order_item",
        "purchase_order_item",
    )
    readonly_fields = ("released_at",)
