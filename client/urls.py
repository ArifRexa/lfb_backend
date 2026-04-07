from rest_framework.routers import DefaultRouter

from client.views import (
    ActionRequiredTaskViewSet,
    BrandKitViewSet,
    ClientViewSet,
    OrderItemViewSet,
    OrderViewSet,
    ShipmentViewSet,
)

app_name = "client"

router = DefaultRouter()
router.register(r"brand-kits", BrandKitViewSet)
router.register(r"orders", OrderViewSet)
router.register(r"order-items", OrderItemViewSet)
router.register(r"action-required-tasks", ActionRequiredTaskViewSet)
router.register(r"shipments", ShipmentViewSet)
router.register(r"clients", ClientViewSet, basename="clients")
urlpatterns = router.urls
