from django.shortcuts import render
from app.utils.views import BaseModelViewSet
from inventory.models import Product
from inventory.serializers import ProductSerializer


class ProductViewSet(BaseModelViewSet):
    queryset = Product.objects.filter(parent__isnull=True).prefetch_related("variants")
    serializer_class = ProductSerializer
