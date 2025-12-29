from rest_framework.routers import DefaultRouter

from client.views import (
    BrandKitViewSet,
    OrderItemViewSet,
    OrderViewSet,
)

app_name = "client"

router = DefaultRouter()
router.register(r"brand-kits", BrandKitViewSet)
router.register(r"orders", OrderViewSet)
router.register(r"order-items", OrderItemViewSet)

urlpatterns = router.urls
