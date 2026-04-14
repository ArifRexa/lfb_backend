from app.utils.views import BaseModelViewSet
from purchase_order.filters import VendorServiceFilterSet, VendorFilterSet
from purchase_order.models import Vendor
from purchase_order.serializers.vendor import VendorSerializer
from purchase_order.models.vendor import VendorService, PricingGroup
from django.core.cache import cache
from rest_framework.response import Response
from purchase_order.serializers.vendor import (
    PricingGroupSerializer,
    VendorServiceSerializer,
)

VENDOR_LIST_CACHE_TTL = 60 * 60 * 24  # Cache for 24 hours
VENDOR_LIST_CACHE_KEYS = "vendors:list:keys"


class VendorViewSet(BaseModelViewSet):
    queryset = Vendor.objects.all()
    serializer_class = VendorSerializer
    search_fields = ["name", "email", "phone_number", "tax_id"]
    filterset_class = VendorFilterSet
    ordering = ["name"]

    def list(self, request, *args, **kwargs):
        cache_key = f"vendors:list:{request.get_full_path()}"

        cached_response = cache.get(cache_key)
        if cached_response is not None:
            res = Response(cached_response)
            res["Cache-Control"] = "private, max-age=60"
            return res

        response = super().list(request, *args, **kwargs)
        cache.set(cache_key, response.data, timeout=VENDOR_LIST_CACHE_TTL)

        cached_keys = cache.get(VENDOR_LIST_CACHE_KEYS, [])
        if cache_key not in cached_keys:
            cached_keys.append(cache_key)
            cache.set(VENDOR_LIST_CACHE_KEYS, cached_keys, timeout=None)

        response["Cache-Control"] = "private, max-age=60"
        return response


class VendorServiceViewSet(BaseModelViewSet):
    queryset = VendorService.objects.all()
    serializer_class = VendorServiceSerializer
    search_fields = ["name", "vendor__name"]
    filterset_fields = ["vendor"]
    filterset_class = VendorServiceFilterSet


class PricingGroupViewSet(BaseModelViewSet):
    queryset = PricingGroup.objects.all()
    serializer_class = PricingGroupSerializer
    search_fields = ["name"]
