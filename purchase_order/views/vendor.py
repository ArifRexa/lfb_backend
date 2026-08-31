from django.utils import timezone
from rest_framework import decorators

from app.utils.views import BaseModelViewSet, ExportMixin
from purchase_order.filters import VendorServiceFilterSet, VendorFilterSet
from purchase_order.models import Vendor
from purchase_order.serializers.vendor import VendorSerializer
from purchase_order.models.vendor import VendorService, PricingGroup
from purchase_order.serializers.vendor import (
    PricingGroupSerializer,
    VendorServiceSerializer,
)


class VendorViewSet(BaseModelViewSet, ExportMixin):
    queryset = Vendor.objects.all()
    serializer_class = VendorSerializer
    search_fields = ["name", "email", "phone_number", "tax_id"]
    filterset_class = VendorFilterSet
    ordering = ["name"]
    ordering_fields = ["name", "vendor_type", "email", "phone_number"]

    @decorators.action(detail=False, methods=["get"], url_path="export/xlsx")
    def export_xlsx(self, request):
        return super().export_xlsx(
            request,
            queryset=self.filter_queryset(self.get_queryset()),
            columns=[
                "id",
                "name",
                "code",
                "vendor_type",
                "email",
                "phone_number",
                "website",
                "address",
                "tax_id",
                "account_number",
                "lead_time_days",
                "charges_shipping",
                "primary_contact_name",
                "primary_contact_email",
                "is_active",
                "created_at",
                "updated_at",
            ],
            rename_columns={
                "id": "ID",
                "name": "Vendor Name",
                "code": "Code",
                "vendor_type": "Vendor Type",
                "email": "Email",
                "phone_number": "Phone Number",
                "website": "Website",
                "address": "Address",
                "tax_id": "Tax ID",
                "account_number": "Account Number",
                "lead_time_days": "Lead Time (Days)",
                "charges_shipping": "Charges Shipping",
                "primary_contact_name": "Primary Contact",
                "primary_contact_email": "Primary Contact Email",
                "is_active": "Active",
                "created_at": "Created At",
                "updated_at": "Updated At",
            },
            ordered_column=[
                "id",
                "name",
                "code",
                "vendor_type",
                "email",
                "phone_number",
            ],
            filename=f"Vendors {timezone.now()}",
        )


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
