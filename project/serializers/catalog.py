from rest_framework import serializers
from app.utils.serializers import BaseModelSerializer
from project.models.catalog import (
    DecorationMethod,
    MerchItem,
    MerchItemBrandSuggestion,
    WorkType,
)


class DecorationMethodSerializer(BaseModelSerializer):
    class Meta:
        model = DecorationMethod
        fields = ["id", "name", "description", "best_for"]


class WorkTypeSerializer(BaseModelSerializer):
    class Meta:
        model = WorkType
        fields = ["id", "name", "category", "description"]


class MerchItemSerializer(BaseModelSerializer):
    class Meta:
        model = MerchItem
        fields = "__all__"


class MerchItemBrandSuggestionSerializer(BaseModelSerializer):
    class Meta:
        model = MerchItemBrandSuggestion
        fields = "__all__"
