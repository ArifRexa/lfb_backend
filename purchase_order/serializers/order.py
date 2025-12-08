from purchase_order.serializers.vendor import MiniVendorServiceSerializer
from project.serializers.project import (
    OnlyProjectDetailsMiniSerializer,
    ProjectMiniSerializer,
)
from user.serializers import MiniUserSerializer
from typing import Any
from app.utils.serializers import BaseModelSerializer
from purchase_order.models import Order, OrderItem
from purchase_order.serializers.vendor import VendorSerializer

from rest_framework import serializers


class OrderItemSerializer(BaseModelSerializer):
    amount = serializers.DecimalField(read_only=True, max_digits=20, decimal_places=2)
    representor_serializers = {"vendor_service": MiniVendorServiceSerializer}

    class Meta:
        model = OrderItem
        fields = "__all__"
        extra_kwargs = {
            "purchase_order": {"required": False},
        }


class OrderSerializer(BaseModelSerializer):
    items = OrderItemSerializer(many=True)

    representor_serializers = {
        "project": OnlyProjectDetailsMiniSerializer,
        "vendor": VendorSerializer,
        "client": MiniUserSerializer,
    }

    class Meta:
        model = Order
        fields = "__all__"

    def create(self, validated_data: dict[str, Any]) -> Any:
        items_data = validated_data.pop("items", [])
        to_create_order_items = []
        purchase_order = Order.objects.create(**validated_data)
        for item_data in items_data:
            item_data["purchase_order"] = purchase_order
            to_create_order_items.append(OrderItem(**item_data))
        OrderItem.objects.bulk_create(to_create_order_items)
        return purchase_order
