from django.contrib.auth import get_user_model
from rest_framework import serializers

from app.utils.serializers import BaseModelSerializer
from client.models import BrandKit, Order, OrderItem
from inventory.serializers import MiniProductSerializer
from user.serializers import UserBasicInfoSerializer

User = get_user_model()


class BrandKitSerializer(BaseModelSerializer):
    class Meta:
        model = BrandKit
        fields = "__all__"


class ClientProfilePublicSerializer(serializers.ModelSerializer):
    """Public serializer for Client Users - queries from User model with CLIENT role."""

    user_id = serializers.IntegerField(source="id", read_only=True)
    name = serializers.CharField(read_only=True)
    email = serializers.EmailField(read_only=True)
    company_name = serializers.SerializerMethodField()

    class Meta:
        model = User
        fields = ["user_id", "name", "email", "company_name"]

    def get_company_name(self, obj):
        """Get company_name from ClientProfile if exists."""
        try:
            return obj.client_profile.company_name if obj.client_profile else ""
        except Exception:
            return ""


class BrandKitPublicSerializer(BaseModelSerializer):
    """Public serializer for BrandKit - exposes all brand kit information."""

    class Meta:
        model = BrandKit
        fields = [
            "id",
            "user",
            "name",
            "tone",
            "design_style",
            "colors",
            "typography",
        ]


class OrderItemSerializer(BaseModelSerializer):
    representor_serializers = {"product": MiniProductSerializer}

    class Meta:
        model = OrderItem
        fields = "__all__"
        extra_kwargs = {"order": {"required": False}}


class OrderSerializer(BaseModelSerializer):
    representor_serializers = {"client": UserBasicInfoSerializer}

    items = OrderItemSerializer(many=True)

    class Meta:
        model = Order
        fields = "__all__"

    def to_representation(self, instance):
        data = super().to_representation(instance)
        data["staffs"] = (
            UserBasicInfoSerializer(instance.staffs, many=True).data
            if instance.staffs
            else None
        )
        return data
