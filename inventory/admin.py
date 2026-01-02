from django.contrib import admin
from inventory.models import InventoryLocation, Location, Product, StockMovement

admin.site.register(Location)


class InventoryLocationInline(admin.TabularInline):
    model = InventoryLocation
    extra = 0


@admin.register(Product)
class ProductAdmin(admin.ModelAdmin):
    inlines = [InventoryLocationInline]
    list_display = ["id", "name", "parent"]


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
    list_display = ("product", "location", "quantity", "shopify_integration")
