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
    packages = PackageSerializer(many=True, required=False, default=list)

    class Meta:
        model = ReceiveShipmentItem
        fields = "__all__"


class ReceiveShipmentSerializer(BaseModelSerializer):
    items = ReceiveShipmentItemSerializer(many=True)

    class Meta:
        model = ReceiveShipment
        fields = "__all__"
