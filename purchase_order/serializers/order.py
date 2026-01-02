import django.db.transaction
from numpy.ma import product
from inventory.constants import MovementTypeChoices
from inventory.serializers import MiniProductSerializer, StockMovementSerializer
from purchase_order.serializers.vendor import MiniVendorServiceSerializer
from project.serializers.project import (
    OnlyProjectDetailsMiniSerializer,
)
from inventory.models import StockMovement
from user.models import User
from user.serializers import MiniUserSerializer
from typing import Any
from app.utils.serializers import BaseModelSerializer
from purchase_order.models import Order, OrderItem, OrderVendorService
from purchase_order.serializers.vendor import VendorSerializer

from rest_framework import serializers
from client.serializers import OrderMiniSerializer as ClientOrderMiniSerializer


class OrderItemSerializer(BaseModelSerializer):
    representor_serializers = {
        "product": MiniProductSerializer,
        "client_order": ClientOrderMiniSerializer,
    }

    class Meta:
        model = OrderItem
        fields = "__all__"
        extra_kwargs = {
            "order": {"required": False},
        }
        validators = []
        ref_name = "purchase_order_item"

    def to_representation(self, instance: Any):
        data = super().to_representation(instance)
        data["client"] = (
            MiniUserSerializer(instance.order.client).data
            if instance.order.client
            else None
        )
        return data


class OrderVendorServiceSerializer(BaseModelSerializer):
    representor_serializers = {"vendor_service": MiniVendorServiceSerializer}

    class Meta:
        model = OrderVendorService
        fields = "__all__"
        extra_kwargs = {
            "order": {"required": False},
        }
        ref_name = "purchase_order_vendor_service"


class OrderSerializer(BaseModelSerializer):
    items = OrderItemSerializer(many=True, required=False)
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

    @django.db.transaction.atomic
    def create(self, validated_data: dict[str, Any]) -> Any:
        items_data = validated_data.pop("items", [])
        vendor_services_data = validated_data.pop("vendor_services", [])
        purchase_order = Order.objects.create(**validated_data)
        to_create_vendor_services = [
            OrderVendorService(**data | {"order": purchase_order})
            for data in vendor_services_data
        ]
        to_create_order_items = [
            OrderItem(**data | {"order": purchase_order}) for data in items_data
        ]
        OrderVendorService.objects.bulk_create(to_create_vendor_services)
        OrderItem.objects.bulk_create(to_create_order_items)
        return purchase_order

    @django.db.transaction.atomic
    def update(self, instance: Any, validated_data: dict[str, Any]) -> Any:
        vendor_services_data = validated_data.pop("vendor_services", None)
        items_data = validated_data.pop("items", None)
        for attr, value in validated_data.items():
            setattr(instance, attr, value)
        instance.save()
        self._upsert_vendor_services(instance, vendor_services_data)
        self._upsert_items(instance, items_data)
        return instance

    def _upsert_vendor_services(
        self, instance: Order, vendor_services_data: list[dict[str, Any]] | None
    ) -> None:
        if vendor_services_data is None:
            return

        existing_services = {
            service.id: service for service in instance.vendor_services.all()
        }
        service_fields = ("vendor_service", "description", "rate", "quantity")
        to_update_services: list[OrderVendorService] = []
        to_create_services: list[OrderVendorService] = []
        processed_service_ids: set[int] = set()

        for service_data in vendor_services_data:
            service_id = service_data.get("id")
            if service_id and service_id in existing_services:
                order_service = existing_services[service_id]
                for field in service_fields:
                    if field in service_data:
                        setattr(order_service, field, service_data[field])
                to_update_services.append(order_service)
                processed_service_ids.add(service_id)
                continue

            service_data = dict(service_data)
            service_data.pop("id", None)
            service_data["order"] = instance
            to_create_services.append(OrderVendorService(**service_data))

        if to_update_services:
            OrderVendorService.objects.bulk_update(to_update_services, service_fields)

        if to_create_services:
            OrderVendorService.objects.bulk_create(to_create_services)

        stale_service_ids = set(existing_services) - processed_service_ids
        if stale_service_ids:
            OrderVendorService.objects.filter(id__in=stale_service_ids).delete()

    def _upsert_items(
        self, instance: Order, items_data: list[dict[str, Any]] | None
    ) -> None:
        if items_data is None:
            return
        if items_data == []:
            OrderItem.objects.filter(order=instance).delete()
            return
        existing_items = {item.id: item for item in instance.items.all()}
        item_fields = ("product", "quantity", "rate")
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


# class OrderReceiveShipmentSerializer(BaseModelSerializer):
#     class OrderItemShipmentReceiveSerializer(BaseModelSerializer):
#         """
#         a serializer with the combination of stock movement, inventory location and order item
#         """

#         class ShipmentReceiveInventoryLocationSerializer(BaseModelSerializer):
#             class Meta:
#                 model = InventoryLocation
#                 fields = ["quantity", "location"]

#         note = serializers.CharField(allow_blank=True)
#         delta = serializers.IntegerField()
#         inventory_locations = ShipmentReceiveInventoryLocationSerializer(many=True)

#         class Meta:
#             model = OrderItem
#             fields = ["id", "product", "delta", "note", "inventory_locations"]

#         def update(self, instance: Any, validated_data: Any) -> Any:
#             return super().update(instance, validated_data)

#     received_items = OrderItemShipmentReceiveSerializer(many=True)
#     staff = serializers.PrimaryKeyRelatedField(
#         queryset=User.objects.all(), allow_null=True
#     )

#     class Meta:
#         model = Order
#         fields = ["received_items", "staff"]

#     @django.db.transaction.atomic
#     def update(self, instance: Order, validated_data: dict[str, Any]) -> Order:
#         received_items = validated_data.get("received_items", [])
#         to_update_items: list[OrderItem] = []
#         to_create_items: list[OrderItem] = []
#         stock_movements: list[StockMovement] = []
#         staff = validated_data.get("staff")

#         if not received_items:
#             return instance

#         existing_items = {
#             item.product_id: item
#             for item in instance.items.select_related("product").all()
#         }
#         for item in received_items:
#             product: Product = item.get("product")
#             delta = item.get("delta")

#             if order_item := existing_items.get(product.id):
#                 to_update_items.append(order_item)

#             else:
#                 order_item = OrderItem(
#                     order=instance,
#                     product=product,
#                     ordered_quantity=0,
#                 )
#                 to_create_items.append(order_item)

#             order_item.received_quantity = order_item.received_quantity + delta
#             if item_stock_movement := product.build_stock_movement(
#                 quantity_delta=delta,
#                 movement_type=MovementTypeChoices.SHIPMENT_IN,
#             ):
#                 item_stock_movement.staff = staff
#                 item_stock_movement.note = item.get("note")
#                 stock_movements.append(item_stock_movement)
#         StockMovement.objects.bulk_create(stock_movements)
#         OrderItem.objects.bulk_create(to_create_items)
#         OrderItem.objects.bulk_update(
#             to_update_items, fields=["received_quantity", "updated_at", "rate"]
#         )
#         return instance


class OrderReceiveShipmentSerializer(serializers.Serializer):
    stock_movements = StockMovementSerializer(many=True)
    staff = serializers.PrimaryKeyRelatedField(queryset=User.objects.all())
    purchase_order = serializers.PrimaryKeyRelatedField(queryset=Order.objects.all())

    def create(self, validated_data: Any) -> Any:
        to_create_stock_movements: list[StockMovement] = []
        stock_movements_data = validated_data.pop("stock_movements", [])
        purchase_order = validated_data.get("purchase_order")
        product_deltas: dict[int, int] = {}

        for movement_data in stock_movements_data:
            product = movement_data.get("product")
            if product:
                product_id = product.id if hasattr(product, "id") else product
                product_deltas[product_id] = product_deltas.get(product_id, 0) + (
                    movement_data.get("quantity_delta") or 0
                )
            movement_data.update(
                {
                    "staff": movement_data.get("staff", validated_data.get("staff")),
                    "movement_type": MovementTypeChoices.SHIPMENT_IN,
                }
            )
            stock_movement_instance = (
                StockMovementSerializer().get_stock_movement_instance(
                    validated_data=movement_data
                )
            )
            to_create_stock_movements.append(stock_movement_instance)

        if purchase_order and product_deltas:
            to_update_items: list[OrderItem] = []
            for order_item in OrderItem.objects.filter(
                order=purchase_order, product_id__in=product_deltas.keys()
            ):
                delta = product_deltas.get(order_item.product_id, 0)
                if not delta:
                    continue
                order_item.received_quantity = order_item.received_quantity + delta
                to_update_items.append(order_item)
            if to_update_items:
                OrderItem.objects.bulk_update(
                    to_update_items, fields=["received_quantity", "updated_at"]
                )
        StockMovement.objects.bulk_create(to_create_stock_movements)
        return validated_data
