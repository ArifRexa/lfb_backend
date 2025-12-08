from rest_framework import serializers
from app.utils.serializers import BaseModelSerializer
from inventory.models import InventoryLocation, Product, StockMovement
from user.models import User
from user.serializers import UserBasicInfoSerializer


class InventoryLocationSerializer(BaseModelSerializer):
    class Meta:
        model = InventoryLocation
        fields = "__all__"


class StockMovementSerializer(BaseModelSerializer):
    class Meta:
        model = StockMovement
        fields = "__all__"
        read_only_fields = ["quantity_before", "quantity_after"]


class ProductVariantSerializer(BaseModelSerializer):
    location_qty_mismatch = serializers.IntegerField(read_only=True)
    inventory_locations = InventoryLocationSerializer(many=True, read_only=True)

    class Meta:
        model = Product
        exclude = ["shopify_integration", "parent"]


class ProductSerializer(ProductVariantSerializer):
    variants = ProductVariantSerializer(many=True, read_only=True)
