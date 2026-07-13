from typing import Any

from rest_framework import serializers

from app.schemas import PackageSchema
from app.utils.serializers import BaseModelSerializer
from inventory.constants import MovementTypeChoices
from inventory.models import StockMovement
from purchase_order.constants import OrderStatusChoices
from purchase_order.models import OrderItem
from purchase_order.models.receive_shipment import ReceiveShipment, ReceiveShipmentItem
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
        fields = "__all__"


class ReceiveShipmentSerializer(BaseModelSerializer):
    items = ReceiveShipmentItemSerializer(many=True)

    class Meta:
        model = ReceiveShipment
        fields = "__all__"

    def _create_stock_movements(
        self,
        items: list[ReceiveShipmentItem],
    ):
        from inventory.serializers import StockMovementSerializer

        staff = self.instance.staff
        purchase_order = self.instance.purchase_order

        to_create_stock_movements: list[StockMovement] = []

        product_deltas: dict[int, int] = {}

        for item in items:
            product = item.purchase_order_item.product
            product_deltas[product.id] = (
                product_deltas.get(product.id, 0) + item.quantity
            )

        for k, v in product_deltas.items():
            stock_movement_data = {
                "product": product,
                "quantity_delta": v,
                "staff": staff,
                "movement_type": MovementTypeChoices.SHIPMENT_IN,
                "location_changes": [
                    {
                        "location": item.inventory_location.id,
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

    def _upsert_items(self, items: list[ReceiveShipmentItem]):
        if items is None:
            return
        if self.instance and items == []:
            self.instance.items.all().delete()
            return []

        existing_items = self.instance.items.in_bulk()
        to_create = []
        to_update = []

        for item in items:
            if item.pk in existing_items:
                to_update.append(item)
            else:
                to_create.append(item)

        ReceiveShipmentItem.objects.bulk_create(to_create)
        ReceiveShipmentItem.objects.bulk_update(
            to_update,
            [
                "quantity",
                "packages",
                "inventory_location",
                "purchase_order_item",
            ],
        )
        ReceiveShipmentItem.objects.filter(id__in=existing_items.keys()).delete()

        return to_create + to_update

    def create(self, validated_data: dict[str, Any]):
        items = validated_data.pop("items", [])
        receive_shipment = super().create(validated_data)
        self.instance = receive_shipment
        self._upsert_items(items)
        self._create_stock_movements(items)
        return receive_shipment

    def update(
        self, instance: ReceiveShipment, validated_data: dict[str, Any]
    ) -> ReceiveShipment:
        items = validated_data.pop("items", [])
        receive_shipment = super().update(instance, validated_data)
        self._upsert_items(items)
        self._create_stock_movements(items)
        return receive_shipment
