__all__ = [
    "OrderSerializer",
    "OrderItemSerializer",
    "VendorSerializer",
    "OrderMiniSerializer",
    "VendorMiniSerializer",
]


def __getattr__(name):
    if name in {"OrderSerializer", "OrderItemSerializer", "OrderMiniSerializer"}:
        from .order import OrderItemSerializer, OrderMiniSerializer, OrderSerializer

        mapping = {
            "OrderSerializer": OrderSerializer,
            "OrderItemSerializer": OrderItemSerializer,
            "OrderMiniSerializer": OrderMiniSerializer,
        }
        return mapping[name]

    if name in {"VendorSerializer", "VendorMiniSerializer"}:
        from .vendor import VendorMiniSerializer, VendorSerializer

        mapping = {
            "VendorSerializer": VendorSerializer,
            "VendorMiniSerializer": VendorMiniSerializer,
        }
        return mapping[name]

    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
