from rest_framework.routers import DefaultRouter

from django.urls import path
from inventory.views import (
    InventoryLocationViewSet,
    ProductStockMovementViewSet,
    ProductViewSet,
    ShopifyInventoryWebhookView,
)

app_name = "inventory"

router = DefaultRouter()

router.register("products", ProductViewSet, basename="product")
router.register("locations", InventoryLocationViewSet, basename="location")
router.register(
    r"products/(?P<product_pk>[^/.]+)/movements",
    ProductStockMovementViewSet,
    basename="product-stock-movement",
)

urlpatterns = router.urls + [
    path(
        "webhooks/shopify/inventory/",
        ShopifyInventoryWebhookView.as_view(),
        name="shopify-inventory-webhook",
    )
]
