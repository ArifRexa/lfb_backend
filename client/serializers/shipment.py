from django.db import transaction
from rest_framework import serializers

from app.utils.serializers import BaseModelSerializer
from client.constants import ShipmentStatusChoices
from client.models import Shipment, ShipmentItem
from inventory.serializers import MiniProductSerializerNoInventoryLocation
from user.serializers import AddressSerializer, UserBasicInfoSerializer

from .order import OrderMiniSerializer


class ListShipmentSerializer(BaseModelSerializer):
    @property
    def representor_serializers(self):
        from project.serializers import ProjectMiniSerializer, TaskMiniSerializer

        return {
            "order": OrderMiniSerializer,
            "client": UserBasicInfoSerializer,
            "task": TaskMiniSerializer,
            "project": ProjectMiniSerializer,
        }

    class Meta:
        model = Shipment
        fields = [
            "id",
            "tracking_number",
            "status",
            "ship_via",
            "order",
            "client",
            "task",
            "order_date",
            "created_at",
            "updated_at",
        ]


class ShipmentMiniSerializer(BaseModelSerializer):
    class Meta:
        model = Shipment
        fields = ["id", "tracking_number", "status", "ship_via"]


class ShipmentItemSerializer(BaseModelSerializer):
    representor_serializers = {"product": MiniProductSerializerNoInventoryLocation}
    amount = serializers.DecimalField(
        max_digits=10,
        decimal_places=3,
        read_only=True,  # Generated fields are implicitly read-only
        normalize_output=True,
    )

    class Meta:
        model = ShipmentItem
        exclude = ["shipment"]


class ShipmentSerializer(BaseModelSerializer):
    items = ShipmentItemSerializer(many=True, required=False)
    amount = serializers.DecimalField(
        max_digits=16, decimal_places=3, read_only=True, normalize_output=True
    )
    place_in_shipstation = serializers.BooleanField(
        write_only=True,
        required=False,
        default=False,
    )
    representor_serializers = {
        "ship_from_address": AddressSerializer,
        "ship_to_address": AddressSerializer,
        "return_to_address": AddressSerializer,
        "order": OrderMiniSerializer,
        "client": UserBasicInfoSerializer,
    }

    class Meta:
        model = Shipment
        fields = "__all__"

    def create(self, validated_data):
        from client.integrations.shipstation import (
            create_or_update_shipstation_order_for_shipment,
        )

        place_in_shipstation = validated_data.pop("place_in_shipstation", False)
        shipment_items_data = validated_data.pop("items", [])

        with transaction.atomic():
            shipment = Shipment.objects.create(**validated_data)

            if shipment_items_data:
                items = [
                    ShipmentItem(shipment=shipment, **item_data)
                    for item_data in shipment_items_data
                ]
                ShipmentItem.objects.bulk_create(items)
                shipment.save(update_fields=["subtotal", "updated_at"])

            if place_in_shipstation:
                if not create_or_update_shipstation_order_for_shipment(shipment):
                    raise serializers.ValidationError(
                        {
                            "place_in_shipstation": (
                                "Failed to create shipment in ShipStation."
                            )
                        }
                    )

        return shipment

    def update(self, instance, validated_data):
        from client.integrations.shipstation import (
            create_or_update_shipstation_order_for_shipment,
        )

        shipment_items_data = validated_data.pop("items", None)

        for attr, value in validated_data.items():
            setattr(instance, attr, value)
        instance.save()

        if (
            shipment_items_data is not None
            and instance.status == ShipmentStatusChoices.PENDING
        ):
            self._upsert_shipment_items(instance, shipment_items_data)
            instance.save(update_fields=["subtotal", "updated_at"])

        if instance.is_shipstation_order or validated_data.pop(
            "place_in_shipstation", False
        ):
            create_or_update_shipstation_order_for_shipment(instance)

        return instance

    def _upsert_shipment_items(self, instance, items_data):

        # Handle empty list - delete all items
        if items_data == []:
            ShipmentItem.objects.filter(shipment=instance).delete()
            return

        existing_items: dict[int, ShipmentItem] = instance.items.in_bulk()
        to_update: list[ShipmentItem] = []
        to_create: list[ShipmentItem] = []

        for item in items_data:
            if existing_item := next(
                filter(
                    lambda x: x.product_id == item.get("product_id"),
                    existing_items.values(),
                ),
                None,
            ):
                existing_item.quantity = item.get("quantity", existing_item.quantity)
                existing_item.unit_price = item.get(
                    "unit_price", existing_item.unit_price
                )
                existing_item.total_price = item.get(
                    "total_price", existing_item.total_price
                )
                to_update.append(existing_item)
                existing_items.pop(existing_item.id)
            else:
                to_create.append(ShipmentItem(**item | {"shipment": instance}))

        ShipmentItem.objects.bulk_create(to_create)
        if to_update:
            ShipmentItem.objects.bulk_update(
                to_update,
                fields=["quantity", "unit_price", "total_price", "updated_at"],
            )

        ShipmentItem.objects.filter(id__in=existing_items.keys()).delete()
