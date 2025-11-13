from rest_framework import serializers
from app.utils.serializers import BaseModelSerializer
from project.models.catalog import (
    DecorationMethod,
    DeliveryMethod,
    MerchCategory,
    MerchItem,
    MerchItemDecoration,
    MerchSizeOption,
    WorkType,
)


class DeliveryMethodSerializer(BaseModelSerializer):
    class Meta:
        model = DeliveryMethod
        fields = ["id", "name", "transit_days", "is_default", "requires_address"]


class DecorationMethodSerializer(BaseModelSerializer):
    class Meta:
        model = DecorationMethod
        fields = ["id", "name", "description", "best_for"]


class WorkTypeSerializer(BaseModelSerializer):
    class Meta:
        model = WorkType
        fields = ["id", "name", "category", "description"]


class MerchSizeOptionSerializer(BaseModelSerializer):
    class Meta:
        model = MerchSizeOption
        fields = ["id", "label", "cut", "minimum_order_quantity"]


class MerchItemDecorationSerializer(BaseModelSerializer):
    representor_serializers = {"decoration_method": DecorationMethodSerializer}

    class Meta:
        model = MerchItemDecoration
        fields = ["id", "decoration_method", "notes"]


class MerchItemSerializer(BaseModelSerializer):
    class Meta:
        model = MerchItem
        fields = "__all__"


class MerchItemSelectorSerializer(BaseModelSerializer):
    """
    A simplified serializer for selecting merch items without all details. used in "new request" forms to generate dropdowns.
    """

    sizes = MerchSizeOptionSerializer(many=True, read_only=True)
    decorations = serializers.SerializerMethodField()

    class Meta:
        model = MerchItem
        fields = [
            "id",
            "name",
            "sizing_notes",
            "sizes",
            "decorations",
        ]

    def get_decorations(self, obj):
        decorations = [link.decoration_method for link in obj.decorations.all()]
        return DecorationMethodSerializer(decorations, many=True).data


class MerchCategorySerializer(BaseModelSerializer):
    items = MerchItemSelectorSerializer(many=True, read_only=True)

    class Meta:
        model = MerchCategory
        fields = ["id", "name", "description", "items"]


class WorkTypeCatalogSerializer(WorkTypeSerializer):
    categories = MerchCategorySerializer(
        many=True, read_only=True, source="merch_categories"
    )

    class Meta(WorkTypeSerializer.Meta):
        fields = WorkTypeSerializer.Meta.fields + ["categories"]
