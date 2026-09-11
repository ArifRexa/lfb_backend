from django.urls import path
from rest_framework.routers import DefaultRouter

from client.views import (
    ActionRequiredTaskViewSet,
    BrandKitViewSet,
    ClientShopRoleViewSet,
    ClientViewSet,
    CompanyViewSet,
    OrderItemViewSet,
    OrderViewSet,
    ShipmentViewSet,
    ShippingReportViewSet,
    ShipStationTrackingWebhookView,
)
from client.views.restock_suggestion import (
    RestockSuggestionItemViewSet,
    RestockSuggestionViewSet,
)
from client.views.sales_report import (
    ClientAdditionalStoreInfoViewSet,
    SalesReportViewSet,
)

app_name = "client"

router = DefaultRouter()
router.register(r"brand-kits", BrandKitViewSet)
router.register(r"orders", OrderViewSet)
router.register(r"order-items", OrderItemViewSet)
router.register(r"action-required-tasks", ActionRequiredTaskViewSet)
router.register(r"shipping-reports", ShippingReportViewSet, basename="shipping-report")
router.register(r"shipments", ShipmentViewSet)
router.register(r"clients", ClientViewSet, basename="clients")
router.register(
    r"client-shop-roles",
    ClientShopRoleViewSet,
    basename="client-shop-role",
)
router.register(r"companies", CompanyViewSet)
router.register(
    r"restock-suggestions",
    RestockSuggestionViewSet,
    basename="restock-suggestion",
)
router.register(
    r"restock-suggestion-items",
    RestockSuggestionItemViewSet,
    basename="restock-suggestion-item",
)
router.register(
    r"additional-store-info",
    ClientAdditionalStoreInfoViewSet,
    basename="client-additional-store-info",
)
router.register(r"sales-reports", SalesReportViewSet, basename="sales-report")
urlpatterns = router.urls
urlpatterns += [
    path(
        "additional-store-info/<int:client_id>/",
        ClientAdditionalStoreInfoViewSet.as_view({"get": "retrieve"}),
        name="client-additional-store-info",
    ),
    path(
        "webhooks/shipstation/tracking/",
        ShipStationTrackingWebhookView.as_view(),
        name="shipstation-tracking-webhook",
    ),
]
