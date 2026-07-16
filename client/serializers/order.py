from typing import Any

from django.contrib.auth import get_user_model
from django.db import transaction
from rest_framework import serializers

from app.utils.serializers import BaseModelSerializer
from client.models import Order, OrderItem
from inventory.serializers import MiniProductSerializer
from project.models import Task
from user.serializers import UserBasicInfoSerializer

User = get_user_model()


class OrderItemSerializer(BaseModelSerializer):
    order_code = serializers.CharField(read_only=True, source="order.code")
    representor_serializers = {"product": MiniProductSerializer}

    class Meta:
        model = OrderItem
        fields = "__all__"
        extra_kwargs = {"order": {"required": False}}
        validators = []


class OrderSerializer(BaseModelSerializer):
    @property
    def representor_serializers(self):
        from project.serializers import TaskMiniSerializer

        return {
            "client": UserBasicInfoSerializer,
            "task": TaskMiniSerializer,
        }

    items = OrderItemSerializer(many=True)

    class Meta:
        model = Order
        fields = "__all__"

    # * keep the below code. we might have to restore that again
    # def validate_project(self, value):
    #     """
    #     Validate that the linked project is approved (has approved_at timestamp).
    #     """
    #     if value is not None and value.approved_at is None:
    #         raise serializers.ValidationError(
    #             "The associated project has not been approved by LFB."
    #         )
    #     return value

    def validate_items(self, data: list):
        grouped: dict[tuple, dict[str, Any]] = {}
        for entry in data:
            product = entry.get("product")
            key = (
                entry.get("id"),
                getattr(product, "id", None),
                entry.get("color"),
                entry.get("unit_cost"),
            )
            if existing := grouped.get(key):
                existing["quantity"] += entry["quantity"]
                continue
            grouped[key] = {
                "id": key[0],
                "product_id": key[1],
                "color": key[2],
                "unit_cost": key[3],
                "quantity": entry["quantity"],
                "delivered_quantity": entry.get("delivered_quantity", 0),
            }
        return list(grouped.values())

    def validate_task(self, task):
        if task and task.customer_order_id:
            raise serializers.ValidationError("This task already has a customer order.")
        return task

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
            from project.serializers.project import ProjectMiniSerializer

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

    @transaction.atomic
    def create(self, validated_data):
        items_data = validated_data.pop("items", [])
        task = validated_data.get("task")

        order = Order.objects.create(**validated_data)
        OrderItem.objects.bulk_create(
            [OrderItem(**item | {"order": order}) for item in items_data]
        )

        if task:
            Task.objects.filter(pk=task.pk).update(customer_order=order)

        return order

    def update(self, instance, validated_data):
        items_data = validated_data.pop("items", None)
        instance = super().update(instance, validated_data)

        if items_data is None:
            return instance  # return the updated instance if items not provided
        if items_data == []:
            OrderItem.objects.filter(
                order=instance
            ).delete()  # delete all items if empty list provided
            return instance

        existing_items: dict[int, OrderItem] = instance.items.in_bulk()
        to_update: list[OrderItem] = []
        to_create: list[OrderItem] = []

        for item in items_data:
            if existing_item := next(
                filter(
                    lambda x: (
                        x.product_id == item.get("product_id")
                        and x.color == item.get("color")
                    ),
                    existing_items.values(),
                ),
                None,
            ):
                existing_item.unit_cost = item.get("unit_cost")
                existing_item.quantity = item.get("quantity")
                existing_item.delivered_quantity = item.get("delivered_quantity") or 0
                to_update.append(existing_item)
                existing_items.pop(existing_item.id)
            else:
                to_create.append(OrderItem(**item | {"order": instance}))
        OrderItem.objects.bulk_create(to_create)
        OrderItem.objects.bulk_update(
            to_update, fields=["unit_cost", "quantity", "delivered_quantity"]
        )
        OrderItem.objects.filter(id__in=existing_items.keys()).delete()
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
