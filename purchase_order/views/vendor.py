from app.utils.views import BaseModelViewSet
from purchase_order.filters import VendorServiceFilterSet, VendorFilterSet
from purchase_order.models import Vendor
from purchase_order.serializers.vendor import VendorSerializer
from purchase_order.models.vendor import VendorService, PricingGroup
from django.utils.decorators import method_decorator
from django.views.decorators.cache import cache_page
from rest_framework.response import Response
from purchase_order.serializers.vendor import (
    PricingGroupSerializer,
    VendorServiceSerializer,
)


class VendorViewSet(BaseModelViewSet):
    queryset = Vendor.objects.all()
    serializer_class = VendorSerializer
    search_fields = ["name", "email", "phone_number", "tax_id"]
    filterset_class = VendorFilterSet
    ordering = ["name"]
    ordering_fields = ["name", "vendor_type", "email", "phone_number"]

    # @method_decorator(cache_page(60 * 5))
    # def list(self, request, *args, **kwargs):
    #     return super().list(request, *args, **kwargs)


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
