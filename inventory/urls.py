from rest_framework.routers import DefaultRouter

from django.urls import path
from inventory.views import (
    InventoryLocationViewSet,
    ProductViewSet,
    ShopifyInventoryWebhookView,
    StockMovementViewSet,
)

app_name = "inventory"

router = DefaultRouter()

router.register("products", ProductViewSet, basename="product")
router.register("locations", InventoryLocationViewSet, basename="location")
router.register("stock-movements", StockMovementViewSet, basename="stock_movements")

urlpatterns = router.urls + [
    path(
        "webhooks/shopify/inventory/",
        ShopifyInventoryWebhookView.as_view(),
        name="shopify-inventory-webhook",
    )
]
