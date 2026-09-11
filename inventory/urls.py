from django.urls import path
from rest_framework.routers import DefaultRouter

from inventory.views import (
    FinishedProductViewSet,
    InventoryLocationViewSet,
    InventoryReservationViewSet,
    ProductViewSet,
    ShopifyInventoryWebhookView,
    ShopifyLocationViewSet,
    StockMovementViewSet,
    generate_store_reorder,
)

app_name = "inventory"

router = DefaultRouter()

router.register("products", ProductViewSet, basename="product")
router.register(
    "finished-products", FinishedProductViewSet, basename="finished_product"
)
router.register("locations", InventoryLocationViewSet, basename="location")
router.register("stock-movements", StockMovementViewSet, basename="stock_movements")
router.register("reservations", InventoryReservationViewSet, basename="reservation")
router.register(
    "shopify-locations", ShopifyLocationViewSet, basename="shopify_location"
)

urlpatterns = router.urls + [
    path(
        "webhooks/shopify/inventory/",
        ShopifyInventoryWebhookView.as_view(),
        name="shopify-inventory-webhook",
    ),
    path(
        "generate-store-reorder/",
        generate_store_reorder,
        name="generate-store-reorder",
    ),
]
