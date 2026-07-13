from typing import Any

from rest_framework import serializers

from app.schemas import PackageSchema
from app.utils.serializers import BaseModelSerializer
from purchase_order.models.receive_shipment import ReceiveShipment, ReceiveShipmentItem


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
            if item.id in existing_items:
                to_update.append(item)
            else:
                to_create.append(item)

        ReceiveShipmentItem.objects.bulk_create(to_create)
        ReceiveShipmentItem.objects.bulk_update(
            to_update,
            [
                "quantity",
                "packages",
                "product",
                "inventory_location",
                "purchase_order_item",
            ],
        )
        ReceiveShipmentItem.objects.filter(id__in=existing_items.keys()).delete()

        return to_create + to_update

    def create(self, validated_data: dict[str, Any]):
        items = validated_data.pop("items", [])
        shipment = super().create(validated_data)
        self._upsert_items(items)
        return shipment

    def update(
        self, instance: ReceiveShipment, validated_data: dict[str, Any]
    ) -> ReceiveShipment:
        items = validated_data.pop("items", [])
        shipment = super().update(instance, validated_data)
        self._upsert_items(items)
        return shipment
