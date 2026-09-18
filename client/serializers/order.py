from typing import Any

from django.contrib.auth import get_user_model
from django.db import transaction
from rest_framework import serializers

from app.utils.serializers import BaseModelSerializer
from client.models import Order, OrderItem
from client.services.restock_suggestion import sync_order_products_table
from inventory.serializers import MiniProductSerializer
from inventory.services.reservation import sync_co_item_reservations
from project.models import Task
from user.serializers import UserBasicInfoSerializer

User = get_user_model()


class ListOrderSerializer(BaseModelSerializer):
    from project.serializers import ProjectMiniSerializer

    project_info = ProjectMiniSerializer(read_only=True, source="task.project")

    @property
    def representor_serializers(self):
        from project.serializers import TaskMiniSerializer

        return {
            "client": UserBasicInfoSerializer,
            "task": TaskMiniSerializer,
        }

    class Meta:
        model = Order
        fields = [
            "id",
            "code",
            "client",
            "project_info",
            "status",
            "client",
            "task",
            "order_date",
            "created_at",
            "updated_at",
            "in_delivery_at",
            "delivered_at",
        ]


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
                f"Minimum order for {product.name} is {minimum} unit(s). "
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
        """Return the larger of sold quantity and the configured MOQ."""
        return max(int(product.minimum_order_quantity or 0), int(quantity))

    def validate(self, attrs):
        quantity = attrs.get("quantity", getattr(self.instance, "quantity", None))
        product = attrs.get("product", getattr(self.instance, "product", None))
        if product is not None and quantity is not None:
            """
            Check if the quantity is greater than or equal to the minimum order quantity
            """
            moq = product.minimum_order_quantity
            if quantity < moq:
                raise serializers.ValidationError(
                    {
                        "quantity": (
                            f"The quantity must be greater than or equal to {moq}"
                        )
                    }
                )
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
                "unit_price",
                "delivered_quantity",
            ],
        )
        OrderItem.objects.filter(id__in=existing_items.keys()).delete()
        # Prefetch from with_items() stays stale after delete/create; sync the
        # live item set and drop the cache so later reads hit the DB.
        if getattr(instance, "_prefetched_objects_cache", None):
            instance._prefetched_objects_cache.pop("items", None)
        sync_co_item_reservations(instance, to_update_items + to_create_items)

    @transaction.atomic
    def create(self, validated_data):
        items_data = validated_data.pop("items", [])
        task = validated_data.get("task")

        order = Order.objects.create(**validated_data)
        self._upsert_items(order, items_data)

        if task:
            Task.objects.filter(pk=task.pk).update(customer_order=order)
        sync_order_products_table(order)

        return order

    @transaction.atomic
    def update(self, instance, validated_data):
        items_data = validated_data.pop("items", None)
        task = validated_data.get("task")
        instance = super().update(instance, validated_data)
        self._upsert_items(instance, items_data)

        if task and task.customer_order_id != instance.pk:
            Task.objects.filter(pk=task.pk).update(customer_order=instance)
        sync_order_products_table(instance)
        return instance


class OrderMiniSerializer(BaseModelSerializer):
    project_name = serializers.CharField(source="project.name", read_only=True)
    client_name = serializers.CharField(source="client.name", read_only=True)
    shopify_order_number = serializers.SerializerMethodField()

    def get_shopify_order_number(self, obj:Order):
        return getattr(obj.additional_info, "shopify_order_number", None)

    class Meta:
        model = Order
        fields = [
            "id",
            "code",
            "project_name",
            "client_name",
            "shopify_order_number",
        ]
