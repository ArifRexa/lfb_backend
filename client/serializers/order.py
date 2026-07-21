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
    id = serializers.IntegerField(required=False)
    order_code = serializers.CharField(read_only=True, source="order.code")
    representor_serializers = {"product": MiniProductSerializer}

    class Meta:
        model = OrderItem
        fields = "__all__"
        extra_kwargs = {"order": {"required": False}}
        validators = []

    @staticmethod
    def minimum_order_quantity_message(product, quantity: int) -> str | None:
        """Return the client-facing MOQ error for a product quantity, if any."""
        minimum = product.minimum_order_quantity
        if minimum and quantity < minimum:
            return (
                f"Minimum order for {product.name} is {minimum} units. "
                f"Adjust quantity to {minimum} or more."
            )
        return None

    @staticmethod
    def enforce_minimum_order_quantity(product, quantity: int) -> None:
        if message := OrderItemSerializer.minimum_order_quantity_message(
            product, quantity
        ):
            raise serializers.ValidationError(message)

    @staticmethod
    def quantity_at_or_above_moq(product, quantity: int) -> int:
        """Raise a positive restock recommendation to the configured MOQ."""
        minimum = product.minimum_order_quantity
        if quantity > 0 and minimum and quantity < minimum:
            return minimum
        return quantity

    def validate(self, attrs):
        quantity = attrs.get("quantity", getattr(self.instance, "quantity", None))
        product = attrs.get("product", getattr(self.instance, "product", None))
        if product is not None and quantity is not None:
            if message := self.minimum_order_quantity_message(product, quantity):
                raise serializers.ValidationError({"quantity": message})
        return attrs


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

    # def validate_items(self, data: list):
    #     grouped: dict[tuple, dict[str, Any]] = {}
    #     for entry in data:
    #         product = entry.get("product")
    #         key = (
    #             entry.get("id"),
    #             getattr(product, "id", None),
    #             entry.get("color"),
    #             entry.get("unit_cost"),
    #         )
    #         if existing := grouped.get(key):
    #             existing["quantity"] += entry["quantity"]
    #             continue
    #         grouped[key] = {
    #             "id": key[0],
    #             "product_id": key[1],
    #             "color": key[2],
    #             "unit_cost": key[3],
    #             "quantity": entry["quantity"],
    #             "delivered_quantity": entry.get("delivered_quantity", 0),
    #         }
    #     return list(grouped.values())

    def validate_task(self, task):
        if not task:
            return task
        if task.customer_order_id and (
            self.instance is None or task.customer_order_id != self.instance.pk
        ):
            raise serializers.ValidationError(
                "This task has already been linked to another order. Please link to a different task."
            )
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

    def _upsert_items(self, instance: Order, items_data: list[dict[str, Any]]) -> None:
        if not items_data:
            return
        if items_data == []:
            instance.items.all().delete()
            return

        existing_items = instance.items.in_bulk()
        to_update_items = []
        to_create_items = []

        for item in items_data:
            if existing_item := existing_items.pop(item.get("id"), None):
                for key, value in item.items():
                    if key == "id":
                        continue
                    setattr(existing_item, key, value)
                to_update_items.append(existing_item)
            else:
                to_create_items.append(OrderItem(**item | {"order": instance}))

        OrderItem.objects.bulk_create(to_create_items)
        OrderItem.objects.bulk_update(
            to_update_items,
            fields=[
                "product_id",
                "color",
                "quantity",
                "unit_cost",
                "delivered_quantity",
            ],
        )
        OrderItem.objects.filter(id__in=existing_items.keys()).delete()

    @transaction.atomic
    def create(self, validated_data):
        items_data = validated_data.pop("items", [])
        task = validated_data.get("task")

        order = Order.objects.create(**validated_data)
        self._upsert_items(order, items_data)

        if task:
            Task.objects.filter(pk=task.pk).update(customer_order=order)

        return order

    @transaction.atomic
    def update(self, instance, validated_data):
        items_data = validated_data.pop("items", None)
        task = validated_data.get("task")
        instance = super().update(instance, validated_data)
        self._upsert_items(instance, items_data)

        if task and task.customer_order_id != instance.pk:
            Task.objects.filter(pk=task.pk).update(customer_order=instance)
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
