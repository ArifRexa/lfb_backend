from rest_framework.routers import DefaultRouter
from billing.views import BillViewSet, BillableProjectViewSet, InvoiceViewSet

app_name = "billing"

router = DefaultRouter()
router.register(r"bills", BillViewSet, basename="bill")
router.register(r"invoices", InvoiceViewSet, basename="invoice")
router.register(
    "billable-projects", BillableProjectViewSet, basename="billable-projects"
)

urlpatterns = router.urls
