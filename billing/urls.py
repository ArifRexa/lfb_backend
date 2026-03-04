from rest_framework.routers import DefaultRouter
from billing.views import (
    BillableProjectViewSet,
    InvoiceViewSet,
    PayableBillViewSet,
    QuickBooksIntegrationView,
)

app_name = "billing"

router = DefaultRouter()
router.register(r"bills", PayableBillViewSet, basename="bill")
router.register(r"invoices", InvoiceViewSet, basename="invoice")
router.register(
    "billable-projects", BillableProjectViewSet, basename="billable-projects"
)
router.register(
    "quickbooks-integration", QuickBooksIntegrationView, basename="quickbooks-integration"
)

urlpatterns = router.urls
