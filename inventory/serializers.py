from rest_framework import serializers
from app.utils.serializers import BaseModelSerializer
from inventory.models import InventoryLocation, Product


class InventoryLocationSerializer(BaseModelSerializer):
    class Meta:
        model = InventoryLocation
        fields = "__all__"


class ProductVariantSerializer(BaseModelSerializer):
    location_qty_mismatch = serializers.IntegerField(read_only=True)
    inventory_locations = InventoryLocationSerializer(many=True, read_only=True)

    class Meta:
        model = Product
        exclude = ["shopify_integration", "parent"]


class ProductSerializer(ProductVariantSerializer):
    variants = ProductVariantSerializer(many=True, read_only=True)
