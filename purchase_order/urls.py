from rest_framework.routers import DefaultRouter
from purchase_order.views import OrderViewSet, VendorViewSet

app_name = "purchase_order"

router = DefaultRouter()
router.register(r"orders", OrderViewSet, basename="order")
router.register(r"vendors", VendorViewSet, basename="vendor")


urlpatterns = router.urls
