from rest_framework import serializers
from app.utils.serializers import BaseModelSerializer
from project.models.catalog import (
    DecorationMethod,
    DeliveryMethod,
    MerchItem,
    MerchItemBrandSuggestion,
    WorkType,
)


class WorkTypeStandaloneSerializer(BaseModelSerializer):
    class Meta:
        model = WorkType
        fields = "__all__"


class DecorationMethodSerializer(BaseModelSerializer):
    class Meta:
        model = DecorationMethod
        fields = ["id", "name", "description", "best_for"]


class DeliveryMethodSerializer(BaseModelSerializer):
    class Meta:
        model = DeliveryMethod
        fields = ["id", "name", "requires_address"]


class WorkTypeSerializer(BaseModelSerializer):
    delivery_methods = DeliveryMethodSerializer(many=True, read_only=True)

    class Meta:
        model = WorkType
        fields = ["id", "name", "category", "description", "delivery_methods"]


class MerchItemSerializer(BaseModelSerializer):
    class Meta:
        model = MerchItem
        fields = "__all__"

    def to_representation(self, instance):
        data = super().to_representation(instance)
        data["decoration_methods"] = (
            DecorationMethodSerializer(
                instance.decoration_methods.all(), many=True
            ).data
            if instance.decoration_methods.exists()
            else []
        )
        return data


class MerchItemBrandSuggestionSerializer(BaseModelSerializer):
    class Meta:
        model = MerchItemBrandSuggestion
        fields = "__all__"
