from rest_framework.routers import DefaultRouter

from client.views import (
    ActionRequiredTaskViewSet,
    BrandKitViewSet,
    ClientDetailsViewSet,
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
router.register(r"clients", ClientDetailsViewSet, basename="client-details")
urlpatterns = router.urls
