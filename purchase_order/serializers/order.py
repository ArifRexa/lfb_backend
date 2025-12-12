from inventory.serializers import MiniProductSerializer
from purchase_order.serializers.vendor import MiniVendorServiceSerializer
from project.serializers.project import (
    OnlyProjectDetailsMiniSerializer,
    ProjectMiniSerializer,
)
from user.serializers import MiniUserSerializer
from typing import Any
from app.utils.serializers import BaseModelSerializer
from purchase_order.models import Order, OrderItem, OrderVendorService
from purchase_order.serializers.vendor import VendorSerializer

from rest_framework import serializers


class OrderItemSerializer(BaseModelSerializer):
    amount = serializers.DecimalField(read_only=True, max_digits=20, decimal_places=2)
    representor_serializers = {"product": MiniProductSerializer}

    class Meta:
        model = OrderItem
        fields = "__all__"
        extra_kwargs = {
            "order": {"required": False},
        }
        ref_name = "purchase_order_item"


class OrderVendorServiceSerializer(BaseModelSerializer):
    amount = serializers.DecimalField(read_only=True, max_digits=20, decimal_places=2)
    representor_serializers = {"vendor_service": MiniVendorServiceSerializer}

    class Meta:
        model = OrderVendorService
        fields = "__all__"
        extra_kwargs = {
            "order": {"required": False},
        }


class OrderSerializer(BaseModelSerializer):
    items = OrderItemSerializer(many=True)
    vendor_services = OrderVendorServiceSerializer(many=True)
    representor_serializers = {
        "project": OnlyProjectDetailsMiniSerializer,
        "vendor": VendorSerializer,
        "client": MiniUserSerializer,
    }

    class Meta:
        model = Order
        fields = "__all__"
        ref_name = "purchase_order"

    def create(self, validated_data: dict[str, Any]) -> Any:
        items_data = validated_data.pop("items", [])
        vendor_services_data = validated_data.pop("vendor_services", [])
        purchase_order = Order.objects.create(**validated_data)

        to_create_vendor_services = [
            OrderVendorService(**data | {"order": purchase_order})
            for data in items_data
        ]
        to_create_order_items = [
            OrderItem(**data | {"order": purchase_order})
            for data in vendor_services_data
        ]
        OrderVendorService.objects.bulk_create(to_create_vendor_services)
        OrderItem.objects.bulk_create(to_create_order_items)
        return purchase_order

    def update(self, instance: Any, validated_data: dict[str, Any]) -> Any:
        items_data = validated_data.pop("items", None)
        instance = super().update(instance, validated_data)

        if items_data is None:
            return instance

        existing_items = {item.id: item for item in instance.items.all()}
        item_fields = ("vendor_service", "description", "rate", "quantity")
        to_update: list[OrderItem] = []
        to_create: list[OrderItem] = []
        processed_ids: set[int] = set()

        for item_data in items_data:
            item_id = item_data.get("id")
            if item_id and item_id in existing_items:
                order_item = existing_items[item_id]
                for field in item_fields:
                    if field in item_data:
                        setattr(order_item, field, item_data[field])
                to_update.append(order_item)
                processed_ids.add(item_id)
                continue

            item_data = dict(item_data)
            item_data.pop("id", None)
            item_data["order"] = instance
            to_create.append(OrderItem(**item_data))

        if to_update:
            OrderItem.objects.bulk_update(to_update, item_fields)

        if to_create:
            OrderItem.objects.bulk_create(to_create)

        stale_ids = set(existing_items) - processed_ids
        if stale_ids:
            OrderItem.objects.filter(id__in=stale_ids).delete()

        return instance
