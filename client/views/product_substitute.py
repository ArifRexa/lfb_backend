from __future__ import annotations

from rest_framework.permissions import IsAuthenticated

from app.utils.filters import client_company_audience_lookups
from app.utils.views import BaseModelViewSet
from client.filters import ProductSubstituteFilterSet
from client.models import ProductSubstitute
from client.permissions import ProductSubstitutePermission
from client.serializers.product_substitute import ProductSubstituteSerializer


class ProductSubstituteViewSet(BaseModelViewSet):
    """Ordered substitute chain per product.

    Staff manage the links; clients and company roles get read-only access to
    the chains of their own products. List responses come back in chain order,
    so filtering by one product (``?product=123``) yields the fallback
    preference order directly.
    """

    queryset = ProductSubstitute.objects.select_related(
        "product", "substitute"
    ).order_by("product_id", "ordering", "id")
    serializer_class = ProductSubstituteSerializer
    filterset_class = ProductSubstituteFilterSet
    permission_classes = [IsAuthenticated, ProductSubstitutePermission]
    search_fields = [
        "product__name",
        "product__sku",
        "substitute__name",
        "substitute__sku",
    ]
    ordering = ["product_id", "ordering", "id"]
    audience_lookups = client_company_audience_lookups("product__client")
