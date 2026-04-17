import django.db.transaction
from inventory.constants import MovementTypeChoices
from project.serializers import ProjectMiniSerializer
from purchase_order.serializers.vendor import (
    MiniVendorServiceSerializer,
    VendorMiniSerializer,
)
from inventory.models import StockMovement
from user.models import User
from user.serializers import MiniUserSerializer
from user.serializers.address import AddressSerializer
from typing import Any, Iterable
from app.utils.serializers import BaseModelSerializer
from purchase_order.models import Order, OrderItem, OrderVendorService
from purchase_order.serializers.vendor import VendorSerializer
from rest_framework import serializers
from client.serializers import (
    OrderItemSerializer as ClientOrderItemSerializer,
)

# Matches Prefetch(..., to_attr=...) on OrderViewSet for line-level vendor services.
LINE_VENDOR_SERVICES_PREFETCH_TO_ATTR = "_prefetched_line_vendor_services"


class OrderVendorServiceSerializer(BaseModelSerializer):
    id = serializers.IntegerField(required=False)

    representor_serializers = {
        "vendor_service": MiniVendorServiceSerializer,
        "project": ProjectMiniSerializer,
    }

    class Meta:
        model = OrderVendorService
        fields = "__all__"
        extra_kwargs = {
            "order": {"required": False},
            "ordering": {"required": False},
        }
        ref_name = "purchase_order_vendor_service"


class OrderItemSerializer(BaseModelSerializer):
    id = serializers.IntegerField(required=False)   
    amount = serializers.DecimalField(max_digits=10, decimal_places=2, read_only=True)
    project = ProjectMiniSerializer(
        source="client_order_item.order.project", read_only=True
    )
    linked_services = serializers.SerializerMethodField()

    def get_linked_services(self, obj):
        order = obj.order
        prefetched = getattr(order, LINE_VENDOR_SERVICES_PREFETCH_TO_ATTR, None)
        if prefetched is not None:
            services = [
                s
                for s in prefetched
                if s.client_order_item_id == obj.client_order_item_id
            ]
            services.sort(key=lambda s: (s.ordering, s.id))
            return OrderVendorServiceSerializer(services, many=True).data
        qs = obj.client_order_item.linked_services.filter(order_id=obj.order_id).order_by(
            "ordering", "id"
        )
        return OrderVendorServiceSerializer(qs, many=True).data

    @property
    def representor_serializers(self):
        from inventory.serializers import MiniProductSerializer

        return {
            "product": MiniProductSerializer,
            "client_order_item": ClientOrderItemSerializer,
            "client": MiniUserSerializer,
        }

    class Meta:
        model = OrderItem
        fields = "__all__"
        extra_kwargs = {
            "order": {"required": False},
        }
        validators = []
        ref_name = "purchase_order_item"


class OrderSerializer(BaseModelSerializer):
    items = OrderItemSerializer(many=True, required=False)
    vendor_services = OrderVendorServiceSerializer(many=True)

    representor_serializers = {
        "vendor": VendorSerializer,
        "ship_to_address": AddressSerializer,
        "billing_address": AddressSerializer,
    }

    readonly_fields = [
        "pending_at",
        "placed_at",
        "accepted_at",
        "in_transit_at",
        "out_for_delivery_at",
        "delivered_at",
        "returned_at",
    ]

    class Meta:
        model = Order
        fields = "__all__"
        ref_name = "purchase_order"

    def validate_items(self, data: list):
        grouped: dict[tuple, dict[str, Any]] = {}
        for entry in data:
            product = entry.get("product")
            client = entry.get("client")
            client_order_item = entry.get("client_order_item")

            key = (
                entry.get("id"),
                getattr(product, "id", None),
                getattr(client, "id", None),
                entry.get("color"),
                entry.get("unit_cost"),
                getattr(client_order_item, "id", None),
            )

            if existing := grouped.get(key):
                existing["quantity"] += entry["quantity"]
                continue

            grouped[key] = {
                "id": key[0],
                "product_id": key[1],
                "client_id": key[2],
                "color": key[3],
                "unit_cost": key[4],
                "client_order_item_id": key[5],
                "quantity": entry["quantity"],
            }

        return list(grouped.values())

    @django.db.transaction.atomic
    def create(self, validated_data: dict[str, Any]) -> Any:
        items_data = validated_data.pop("items", [])
        vendor_services_data = validated_data.pop("vendor_services", [])

        purchase_order = Order.objects.create(**validated_data)

        # Vendor services with ordering support
        to_create_vendor_services = []
        for index, data in enumerate(vendor_services_data):
            data = dict(data)

            data.pop("id", None)
            data.pop("ordering", None)  # ignore frontend ordering

            to_create_vendor_services.append(
                OrderVendorService(
                    **data,
                    order=purchase_order,
                    ordering=index,  # backend controlled order
                )
            )

        to_create_order_items = [
            OrderItem(**data | {"order": purchase_order}) for data in items_data
        ]

        OrderVendorService.objects.bulk_create(to_create_vendor_services)
        OrderItem.objects.bulk_create(to_create_order_items)

        return purchase_order

    @django.db.transaction.atomic
    def update(self, instance: Order, validated_data: dict[str, Any]) -> Any:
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

        if vendor_services_data == []:
            instance.vendor_services.all().delete()
            return

        existing_services = instance.vendor_services.in_bulk()
        to_update_services: list[OrderVendorService] = []
        to_create_services: list[OrderVendorService] = []

        service_fields = [
            "vendor_service",
            "description",
            "rate",
            "quantity",
            "ordering",
            "client_order_item",
            "customer_order",
        ]

        for index, service_data in enumerate(vendor_services_data):
            service_data = dict(service_data)
            service_data.pop("ordering", None)  # backend controlled ordering
            service_id = service_data.pop("id", None)

            if service_id is not None and (
                order_service := existing_services.pop(service_id, None)
            ):
                to_update_services.append(order_service)
            else:
                order_service = OrderVendorService(order=instance)
                to_create_services.append(order_service)

            order_service.order = instance
            order_service.ordering = index
            for attr, value in service_data.items():
                setattr(order_service, attr, value)

        if to_update_services:
            OrderVendorService.objects.bulk_update(
                to_update_services,
                service_fields,
            )

        if to_create_services:
            OrderVendorService.objects.bulk_create(to_create_services)

        if existing_services:
            OrderVendorService.objects.filter(id__in=list(existing_services.keys())).delete()

    def _upsert_items(
        self, instance: Order, items_data: list[dict[str, Any]] | None
    ) -> None:

        if items_data is None:
            return

        if items_data == []:
            OrderItem.objects.filter(order=instance).delete()
            return

        existing_items: dict[int, OrderItem] = instance.items.in_bulk()
        to_update: list[OrderItem] = []
        to_create: list[OrderItem] = []

        for item in items_data:
            item_data = dict(item)
            item_id = item_data.pop("id", None)
            if item_id is not None and (existing_item := existing_items.pop(item_id, None)):
                to_update.append(existing_item)
            else:
                existing_item = OrderItem(order=instance)
                to_create.append(existing_item)

            existing_item.order = instance
            for attr, value in item_data.items():
                setattr(existing_item, attr, value)

        OrderItem.objects.bulk_create(to_create)
        OrderItem.objects.bulk_update(
            to_update,
            fields=[
                "product",
                "client",
                "client_order_item",
                "color",
                "unit_cost",
                "quantity",
                "order",
            ],
        )
        if existing_items:
            OrderItem.objects.filter(id__in=list(existing_items.keys())).delete()


class OrderReceiveShipmentSerializer(serializers.Serializer):
    staff = serializers.PrimaryKeyRelatedField(queryset=User.objects.all())
    purchase_order = serializers.PrimaryKeyRelatedField(queryset=Order.objects.all())

    def get_fields(self):
        fields = super().get_fields()
        from inventory.serializers import StockMovementSerializer

        fields["stock_movements"] = StockMovementSerializer(many=True)
        return fields

    def create(self, validated_data: Any) -> Any:
        from inventory.serializers import StockMovementSerializer

        to_create_stock_movements: list[StockMovement] = []
        stock_movements_data = validated_data.pop("stock_movements", [])
        purchase_order = validated_data.get("purchase_order")
        product_deltas: dict[int, int] = {}

        for movement_data in stock_movements_data:
            product = movement_data.get("product")
            if product:
                product_id = product.id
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


class OrderMiniSerializer(BaseModelSerializer):
    representor_serializers = {
        "vendor": VendorMiniSerializer,
    }

    class Meta:
        model = Order
        fields = ["id", "code", "vendor"]
