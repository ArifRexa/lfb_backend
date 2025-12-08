from rest_framework import serializers
from app.utils.serializers import BaseModelSerializer
from inventory.models import Product


class ProductVariantSerializer(BaseModelSerializer):
    class Meta:
        model = Product
        exclude = ["shopify_integration", "parent"]


class ProductSerializer(BaseModelSerializer):
    variants = ProductVariantSerializer(many=True, read_only=True)
    location_qty_mismatch = serializers.IntegerField(read_only=True)

    class Meta:
        model = Product
        exclude = ["shopify_integration", "parent"]
