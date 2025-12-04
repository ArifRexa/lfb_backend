from app.utils.serializers import BaseModelSerializer
from inventory.models import Product


class ProductVariantSerializer(BaseModelSerializer):
    class Meta:
        model = Product
        exclude = ["shopify_integration", "parent"]


class ProductSerializer(BaseModelSerializer):
    variants = ProductVariantSerializer(many=True)

    class Meta:
        model = Product
        exclude = ["shopify_integration", "parent"]
