from client.views.company import CompanyViewSet
from client.views.main import (
    ActionRequiredTaskViewSet,
    BrandKitViewSet,
    ClientViewSet,
    OrderItemViewSet,
    OrderViewSet,
)
from client.views.others import ClientShopRoleViewSet
from client.views.product_substitute import ProductSubstituteViewSet
from client.views.shipment import ShipmentViewSet, ShippingReportViewSet

__all__ = [
    "ActionRequiredTaskViewSet",
    "BrandKitViewSet",
    "ClientViewSet",
    "ClientShopRoleViewSet",
    "CompanyViewSet",
    "OrderItemViewSet",
    "OrderViewSet",
    "ProductSubstituteViewSet",
    "ShipmentViewSet",
    "ShippingReportViewSet",
]
