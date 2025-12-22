from django.contrib.auth import get_user_model
from rest_framework import serializers

from app.utils.serializers import BaseModelSerializer
from client.models import BrandKit, Order, OrderItem
from inventory.serializers import MiniProductSerializer
from user.serializers import UserBasicInfoSerializer
from integration.serializers.gmail import GmailEmailDetailSerializer
from project.serializers.project import ProjectMiniSerializer
from project.models import Project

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

    # Optional field to link or create project
    project_id = serializers.IntegerField(
        write_only=True, required=False, allow_null=True
    )

    class Meta:
        model = Order
        fields = "__all__"

    def create(self, validated_data):
        project_id = validated_data.pop("project_id", None)
        items_data = validated_data.pop("items", [])

        # Link project if provided
        if project_id:
            validated_data["project_id"] = project_id

        order = Order.objects.create(**validated_data)

        # Create items
        for item_data in items_data:
            OrderItem.objects.create(order=order, **item_data)

        return order

    def update(self, instance, validated_data):
        project_id = validated_data.pop("project_id", None)
        items_data = validated_data.pop("items", [])

        # Update project if provided
        if project_id is not None:
            instance.project_id = project_id

        # Update items if provided
        if items_data:
            instance.items.all().delete()
            for item_data in items_data:
                OrderItem.objects.create(order=instance, **item_data)

        # Update order
        for attr, value in validated_data.items():
            setattr(instance, attr, value)
        instance.save()

        return instance

    def to_representation(self, instance):
        data = super().to_representation(instance)

        # Add staffs info
        data["staffs"] = (
            UserBasicInfoSerializer(instance.staffs, many=True).data
            if instance.staffs.exists()
            else []
        )

        # Add project info if available
        if instance.project:
            data["project_info"] = ProjectMiniSerializer(instance.project).data
        else:
            data["project_info"] = None

        # Add email info if available
        if instance.source_email:
            email = instance.source_email
            data["source_email_info"] = {
                "id": email.id,
                "sender_email": email.sender_email,
                "sender_name": email.sender_name,
                "subject": email.subject,
                "body_text": email.body_text,
                "body_html": email.body_html,
                "received_at": email.received_at,
                "attachments_count": email.attachments_count,
            }
        else:
            data["source_email_info"] = None

        return data

    def create(self, validated_data):
        items_data = validated_data.pop("items", [])
        order = Order.objects.create(**validated_data)
        to_create_items = [
            OrderItem(**item_data | {"order": order}) for item_data in items_data
        ]
        OrderItem.objects.bulk_create(to_create_items)
        return order

    def update(self, instance, validated_data):
        items_data = validated_data.pop("items", None)
        instance = super().update(instance, validated_data)

        if items_data is None:
            return instance
        if items_data == []:
            instance.items.all().delete()
            return instance
        existing_items = {item.id: item for item in instance.items.all()}
        item_fields = ("product", "quantity")
        to_update: list[OrderItem] = []
        to_create: list[OrderItem] = []
        processed_ids: set[int] = set()

        for item_data in items_data:
            item_id = item_data.get("id")
            if item_id and item_id in existing_items:
                order_item = existing_items[item_id]
                for field in item_fields:
                    if field in item_data:
                        setattr(order_item, field, item_data[field])
                to_update.append(order_item)
                processed_ids.add(item_id)
                continue

            item_data = dict(item_data)
            item_data.pop("id", None)
            item_data["order"] = instance
            to_create.append(OrderItem(**item_data))

        if to_update:
            OrderItem.objects.bulk_update(to_update, item_fields)
        if to_create:
            OrderItem.objects.bulk_create(to_create)

        stale_ids = set(existing_items) - processed_ids
        if stale_ids:
            OrderItem.objects.filter(id__in=stale_ids).delete()

        return instance


class OrderMiniSerializer(BaseModelSerializer):
    project_name = serializers.CharField(source="project.name", read_only=True)
    client_name = serializers.CharField(source="client.name", read_only=True)

    class Meta:
        model = Order
        fields = [
            "id",
            "code",
            "project_name",
            "client_name",
        ]
