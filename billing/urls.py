from rest_framework.routers import DefaultRouter
from django.urls import path
from billing.views import (
    BillableProjectViewSet,
    InvoiceReportView,
    InvoiceAssetViewSet,
    InvoiceViewSet,
    PayableBillViewSet,
    QuickBooksIntegrationView,
    SalesReportView,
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

router.register("sales-reports", SalesReportView, basename="sales-report")
router.register("invoice-reports", InvoiceReportView, basename="invoice-report")

urlpatterns = router.urls
