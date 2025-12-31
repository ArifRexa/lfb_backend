from django.urls import path
from rest_framework.routers import DefaultRouter
from purchase_order.views import OrderViewSet, VendorViewSet, extract_invoice_data
from purchase_order.views.vendor import PricingGroupViewSet, VendorServiceViewSet
from purchase_order.views.invoice_matching import (
    extract_and_match_invoice,
    confirm_invoice_receipt,
)

app_name = "purchase_order"

router = DefaultRouter()
router.register(r"orders", OrderViewSet, basename="order")
router.register(r"vendors", VendorViewSet, basename="vendor")
router.register(r"vendor-services", VendorServiceViewSet, basename="vendor_service")
router.register(r"pricing-groups", PricingGroupViewSet, basename="pricing_group")

urlpatterns = [
    path("extract-invoice/", extract_invoice_data, name="extract-invoice"),
    path("extract-and-match-invoice/", extract_and_match_invoice, name="extract-and-match-invoice"),
    path("confirm-invoice-receipt/", confirm_invoice_receipt, name="confirm-invoice-receipt"),
] + router.urls
