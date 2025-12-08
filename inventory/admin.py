from django.contrib import admin
from inventory.models import InventoryLocation, Product


class InventoryLocationInline(admin.TabularInline):
    model = InventoryLocation
    extra = 0


@admin.register(Product)
class ProductAdmin(admin.ModelAdmin):
    inlines = [InventoryLocationInline]
