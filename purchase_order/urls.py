from django.urls import path
from rest_framework.routers import DefaultRouter

from purchase_order.views import (
    OrderViewSet,
    VendorFollowUpActionViewSet,
    VendorFollowupViewSet,
    VendorViewSet,
    extract_invoice_data,
)
from purchase_order.views.receive_shipment import ReceiveShipmentViewSet
from purchase_order.views.vendor import PricingGroupViewSet, VendorServiceViewSet

app_name = "purchase_order"

router = DefaultRouter()
router.register(r"orders", OrderViewSet, basename="order")
router.register(r"vendors", VendorViewSet, basename="vendor")
router.register(r"vendor-services", VendorServiceViewSet, basename="vendor_service")
router.register(r"pricing-groups", PricingGroupViewSet, basename="pricing_group")
router.register(
    r"followup-actions", VendorFollowUpActionViewSet, basename="followup_action"
)
router.register(r"followups", VendorFollowupViewSet, basename="followup")
router.register(
    r"receive-shipments", ReceiveShipmentViewSet, basename="receive_shipment"
)
urlpatterns = [
    path("extract-invoice/", extract_invoice_data, name="extract-invoice"),
] + router.urls
