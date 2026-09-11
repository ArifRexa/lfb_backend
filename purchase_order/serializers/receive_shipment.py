from typing import Any

from django.contrib.contenttypes.models import ContentType
from django.db.models import F
from django.db.transaction import atomic
from rest_framework import serializers

from ai_agents.models import Badge, BadgeResolutionMethod, BadgeType
from app.schemas import PackageSchema
from app.utils.serializers import BaseModelSerializer
from inventory.constants import MovementTypeChoices, VariantTypeChoices
from inventory.models import Product, StockMovement
from inventory.serializers import (
    InventoryReservationMiniSerializer,
    ProductBasicInfoSerializer,
)
from inventory.services.reservation import sync_incoming_for_po_items
from purchase_order.constants import OrderStatusChoices
from purchase_order.models import Order, OrderItem
from purchase_order.models.receive_shipment import ReceiveShipment, ReceiveShipmentItem
from user.constants import UserRoleChoices
from user.models import User


class PackageSerializer(serializers.Serializer):
    weight = serializers.FloatField(default=0.0, help_text="Weight in pounds (lbs)")
    length = serializers.FloatField(default=0.0, help_text="Length in inches")
    width = serializers.FloatField(default=0.0, help_text="Width in inches")
    height = serializers.FloatField(default=0.0, help_text="Height in inches")

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        return PackageSchema.model_validate(attrs).model_dump()


class ReceiveShipmentItemSerializer(BaseModelSerializer):
    id = serializers.IntegerField(required=False, allow_null=True)
    packages = PackageSerializer(many=True, required=False, default=list)

    class Meta:
        model = ReceiveShipmentItem
        exclude = ["shipment"]


class ReceiveShipmentSerializer(BaseModelSerializer):
    items = ReceiveShipmentItemSerializer(many=True)

    class Meta:
        model = ReceiveShipment
        fields = "__all__"

    def _create_non_weight_badge_for_products(self, items):
        """
        create badge for each product that has no weight
        assigned to the production lead
        """
        no_weight_products: set[Product] = set()
        for item in items:
            # for finished products, we need to check the parent product
            weighted_product = (
                item.get("purchase_order_item").product.parent
                if item.get("purchase_order_item").product.variant_type
                == VariantTypeChoices.FINISHED
                else item.get("purchase_order_item").product
            )
            if weighted_product.unit_weight is None:
                no_weight_products.add(weighted_product)

        if no_weight_products:
            owner = User.objects.filter(role=UserRoleChoices.PRODUCTION_LEAD).first()
            to_create_badges: list[Badge] = []
            # for product in no_weight_products:
            badge = Badge(
                badge_type=BadgeType.WARNING,
                description=f"Weight check incomplete — {len(no_weight_products)} products have no recorded weight.",
                owner=owner,
                # additional_info={
                #     "product_ids": [product.pk for product in no_weight_products],
                # },
                content_type=ContentType.objects.get_for_model(Product),
                object_id=no_weight_products.pop().pk,
                resolution_method=BadgeResolutionMethod.HUMAN,
                resolution_note="Please record the weight of the products.",
                rule_key="inventory_no_weight",
            )
            to_create_badges.append(badge)
            return Badge.objects.bulk_create(to_create_badges, ignore_conflicts=True)

    def _create_stock_movements(self, items):
        from inventory.serializers import StockMovementSerializer

        staff = self.instance.staff
        purchase_order = self.instance.purchase_order

        to_create_stock_movements: list[StockMovement] = []

        product_deltas: dict[int, int] = {}

        for item in items:
            product = item.get("purchase_order_item").product
            product_deltas[product.id] = product_deltas.get(product.id, 0) + item.get(
                "quantity"
            )

        for k, v in product_deltas.items():
            stock_movement_data = {
                "product": product,
                "quantity_delta": v,
                "staff": staff,
                "movement_type": MovementTypeChoices.SHIPMENT_IN,
                "location_changes": [
                    {
                        "location": item.get("inventory_location").location,
                        "quantity_delta": v,
                    }
                ],
            }
            stock_movement_instance = (
                StockMovementSerializer().get_stock_movement_instance(
                    validated_data=stock_movement_data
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
                sync_incoming_for_po_items(to_update_items)
        created_stock_movements = StockMovement.objects.bulk_create(
            to_create_stock_movements
        )
        if purchase_order:
            is_fully_received = not OrderItem.objects.filter(
                order=purchase_order, received_quantity__lt=F("quantity")
            ).exists()
            if is_fully_received:
                purchase_order.status = OrderStatusChoices.PROCESSED
                purchase_order.save(update_fields=["status"])
        return created_stock_movements

    def _upsert_items(self, items: list):
        if items is None:
            return
        if self.instance and items == []:
            self.instance.items.all().delete()
            return []

        existing_items = self.instance.items.in_bulk()
        to_create = []
        to_update = []

        for item in items:
            if item.get("id") in existing_items:
                to_update.append(
                    ReceiveShipmentItem(
                        id=item.get("id"), **item | {"shipment": self.instance}
                    )
                )
            else:
                to_create.append(
                    ReceiveShipmentItem(**item | {"shipment": self.instance})
                )

        ReceiveShipmentItem.objects.bulk_create(to_create)
        ReceiveShipmentItem.objects.bulk_update(
            to_update,
            [
                "quantity",
                "packages",
                "inventory_location",
                "purchase_order_item",
                "shipment",
            ],
        )
        ReceiveShipmentItem.objects.filter(id__in=existing_items.keys()).delete()

        return to_create + to_update

    @atomic
    def create(self, validated_data: dict[str, Any]):
        items = validated_data.pop("items", [])
        receive_shipment = super().create(validated_data)
        self.instance = receive_shipment
        self._upsert_items(items)
        self._create_stock_movements(items)
        self._create_non_weight_badge_for_products(items)
        return receive_shipment

    @atomic
    def update(
        self, instance: ReceiveShipment, validated_data: dict[str, Any]
    ) -> ReceiveShipment:
        items = validated_data.pop("items", [])
        receive_shipment = super().update(instance, validated_data)
        self._upsert_items(items)
        self._create_stock_movements(items)
        return receive_shipment


class ReceiveShipmentPOSerializer(BaseModelSerializer):
    has_receive_shipments = serializers.BooleanField(read_only=True)
    vendor = serializers.JSONField(read_only=True, source="_vendor")
    count_items = serializers.IntegerField(read_only=True)

    class Meta:
        model = Order
        fields = [
            "id",
            "code",
            "name",
            "vendor",
            "has_receive_shipments",
            "tracking_number",
            "due_date",
            "out_for_delivery_at",
            "due_date",
            "count_items",
            "ship_via",
        ]


class ReceiveShipmentPOItemSerializer(BaseModelSerializer):
    inventory_reservations = InventoryReservationMiniSerializer(many=True)

    representor_serializers = {
        "product": ProductBasicInfoSerializer,
    }

    class Meta:
        model = OrderItem
        fields = "__all__"
