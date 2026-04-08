from rest_framework.routers import DefaultRouter
from django.urls import path
from billing.views import (
    BillableProjectViewSet,
    InvoiceAssetViewSet,
    InvoiceViewSet,
    PayableBillViewSet,
    QuickBooksIntegrationView,
    IdempotentInvoiceView,
)

app_name = "billing"

router = DefaultRouter()
router.register(r"bills", PayableBillViewSet, basename="bill")
router.register(r"invoices", InvoiceViewSet, basename="invoice")
router.register(r"invoice-assets", InvoiceAssetViewSet, basename="invoice_asset")
router.register(
    "billable-projects", BillableProjectViewSet, basename="billable-projects"
)
router.register(
    "quickbooks-integration",
    QuickBooksIntegrationView,
    basename="quickbooks-integration",
)

urlpatterns = router.urls + [
    # Idempotent endpoint for invoice creation
    path(
        "idempotent-invoice/",
        IdempotentInvoiceView.as_view(),
        name="idempotent-invoice",
    ),
]
