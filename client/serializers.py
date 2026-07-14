from typing import Any

from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Count, Q
from rest_framework import serializers

from app.utils.serializers import BaseModelSerializer
from client.constants import ShipmentStatusChoices
from client.models import (
    AdditionalStoreInfo,
    BrandKit,
    Company,
    Order,
    OrderItem,
    RestockSuggestion,
    Shipment,
    ShipmentItem,
)
from client.services.sales_report_extractor import (
    SalesReportFormatError,
    extract_sales_report,
    persist_sales_report,
    save_sales_report,
)
from integration.serializers.gmail import GmailEmailDetailSerializer
from inventory.serializers import MiniProductSerializer
from project.constants import TaskStatusChoices
from project.models import Project, Task
from project.serializers.project import ProjectMiniSerializer, ProjectSerializer
from user.serializers import AddressSerializer, UserBasicInfoSerializer

User = get_user_model()


class AdditionalStoreInfoSerializer(serializers.ModelSerializer):
    client_id = serializers.IntegerField(read_only=True)
    client_name = serializers.CharField(source="client.name", read_only=True)
    client_email = serializers.EmailField(source="client.email", read_only=True)

    class Meta:
        model = AdditionalStoreInfo
        fields = [
            "id",
            "client_id",
            "client_name",
            "client_email",
            "store_name",
            "last_week_sells_info",
            "updated_at",
        ]


class SalesReportUploadSerializer(serializers.Serializer):
    file = serializers.FileField(
        required=True,
        help_text="Hattie B's sales report in .xlsx or .csv format.",
    )

    def validate_file(self, value):
        if not value.name.lower().endswith((".xlsx", ".csv")):
            raise serializers.ValidationError(
                "File must have an .xlsx or .csv extension."
            )
        if value.size > 10 * 1024 * 1024:
            raise serializers.ValidationError("File size must not exceed 10 MB.")
        return value

    def create(self, validated_data):
        uploaded_file = validated_data["file"]

        try:
            extracted = extract_sales_report(uploaded_file)
        except SalesReportFormatError as exc:
            raise serializers.ValidationError({"file": str(exc)}) from exc

        try:
            with transaction.atomic():
                database_result = persist_sales_report(extracted)
                uploaded_file.seek(0)
                saved_file = save_sales_report(uploaded_file)
        except SalesReportFormatError as exc:
            raise serializers.ValidationError({"file": str(exc)}) from exc

        return {"file": saved_file, "database": database_result, **extracted}


class BrandKitSerializer(BaseModelSerializer):
    class Meta:
        model = BrandKit
        fields = "__all__"


class CompanySerializer(BaseModelSerializer):
    class Meta:
        model = Company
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


class ClientProjectSerializer(ProjectSerializer):
    """
    Custom ProjectSerializer that includes task statistics for the client details endpoint
    """

    task_stats = serializers.SerializerMethodField()

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Remove the client field from representation since it's redundant in client details context
        if "client" in self.fields:
            del self.fields["client"]

    def get_task_stats(self, obj):
        """
        Get task statistics for this specific project
        """
        try:
            tasks = Task.objects.filter(project=obj)

            # Count tasks by status
            status_counts = {}
            for status_choice in TaskStatusChoices.choices:
                status_value = status_choice[0]
                count = tasks.filter(status=status_value).count()
                if count > 0:
                    status_counts[status_value] = count

            # Count top-level tasks (not subtasks)
            top_level_tasks = tasks.filter(parent__isnull=True)

            # Specific status categories that might be of interest
            stats = {
                "total_tasks": tasks.count(),
                "top_level_tasks": top_level_tasks.count(),
                "status_breakdown": status_counts,
                "pending_tasks": top_level_tasks.filter(
                    status=TaskStatusChoices.PENDING
                ).count(),
                "in_progress_tasks": top_level_tasks.filter(
                    status=TaskStatusChoices.IN_PROGRESS
                ).count(),
                "awaiting_approval_tasks": top_level_tasks.filter(
                    status=TaskStatusChoices.AWAITING_APPROVAL
                ).count(),
                "review_tasks": top_level_tasks.filter(
                    status=TaskStatusChoices.REVIEW
                ).count(),
                "completed_tasks": top_level_tasks.filter(
                    status=TaskStatusChoices.COMPLETED
                ).count(),
            }

            return stats
        except Exception as e:
            print(f"Error getting task stats for project {obj.id}: {e}")
            return {}


class ClientDetailsSerializer(serializers.Serializer):
    """
    Serializer for comprehensive client details including projects and task status counts
    """

    client_info = serializers.SerializerMethodField()
    brand_kit = serializers.SerializerMethodField()
    projects = serializers.SerializerMethodField()
    orders = serializers.SerializerMethodField()
    task_summary = serializers.SerializerMethodField()

    def get_client_info(self, obj):
        # obj is the client user instance
        try:
            return UserBasicInfoSerializer(obj, context=self.context).data
        except Exception as e:
            # Log the error for debugging purposes
            print(f"Error serializing client_info: {e}")
            return {}

    def get_brand_kit(self, obj):
        try:
            brand_kits = obj.brand_kits.all()
            return (
                BrandKitPublicSerializer(brand_kits, many=True).data
                if brand_kits.exists()
                else []
            )
        except Exception as e:
            print(f"Error serializing brand_kit: {e}")
            return []

    def get_projects(self, obj):
        try:
            projects = (
                Project.objects.filter(client=obj)
                .select_related("client", "delivery_method", "work_type")
                .prefetch_related("proposal", "merch_items")
            )

            return ClientProjectSerializer(
                projects, many=True, context=self.context
            ).data
        except Exception as e:
            print(f"Error serializing projects: {e}")
            return []

    def get_orders(self, obj):
        try:
            orders = (
                Order.objects.filter(client=obj)
                .select_related("client")
                .prefetch_related("staffs", "items", "items__product")
            )

            return OrderSerializer(orders, many=True, context=self.context).data
        except Exception as e:
            print(f"Error serializing orders: {e}")
            return []

    def get_task_summary(self, obj):
        try:
            # Get all tasks for projects belonging to this client
            tasks = Task.objects.filter(project__client=obj)

            # Count tasks by status
            status_counts = {}
            for status_choice in TaskStatusChoices.choices:
                status_value = status_choice[0]
                count = tasks.filter(status=status_value).count()
                if count > 0:
                    status_counts[status_value] = count

            # Also get top-level tasks (not subtasks) for specific status categories
            top_level_tasks = tasks.filter(parent__isnull=True)

            # Specific status categories that might be of interest
            summary = {
                "total_tasks": tasks.count(),
                "top_level_tasks": top_level_tasks.count(),
                "status_breakdown": status_counts,
                "pending_tasks": top_level_tasks.filter(
                    status=TaskStatusChoices.PENDING
                ).count(),
                "in_progress_tasks": top_level_tasks.filter(
                    status=TaskStatusChoices.IN_PROGRESS
                ).count(),
                "awaiting_approval_tasks": top_level_tasks.filter(
                    status=TaskStatusChoices.AWAITING_APPROVAL
                ).count(),
                "review_tasks": top_level_tasks.filter(
                    status=TaskStatusChoices.REVIEW
                ).count(),
                "completed_tasks": top_level_tasks.filter(
                    status=TaskStatusChoices.COMPLETED
                ).count(),
            }

            return summary
        except Exception as e:
            print(f"Error serializing task_summary: {e}")
            return {}


class ClientProjectTaskTimerElapsedSerializer(serializers.Serializer):
    id = serializers.IntegerField(read_only=True)
    name = serializers.CharField(read_only=True)
    timer_elapsed = serializers.DurationField(read_only=True)


class ShipmentItemSerializer(BaseModelSerializer):
    representor_serializers = {"product": MiniProductSerializer}
    amount = serializers.DecimalField(
        max_digits=10,
        decimal_places=2,
        read_only=True,  # Generated fields are implicitly read-only
    )

    class Meta:
        model = ShipmentItem
        exclude = ["shipment"]


class ShipmentSerializer(BaseModelSerializer):
    items = ShipmentItemSerializer(many=True, required=False)
    amount = serializers.DecimalField(max_digits=16, decimal_places=2, read_only=True)
    place_in_shipstation = serializers.BooleanField(
        write_only=True,
        required=False,
        default=False,
    )
    representor_serializers = {
        "ship_from_address": AddressSerializer,
        "ship_to_address": AddressSerializer,
        "return_to_address": AddressSerializer,
        "order": OrderMiniSerializer,
        "client": UserBasicInfoSerializer,
    }

    class Meta:
        model = Shipment
        fields = "__all__"

    def create(self, validated_data):
        from client.integrations.shipstation import (
            create_shipstation_order_for_shipment,
        )

        place_in_shipstation = validated_data.pop("place_in_shipstation", False)
        shipment_items_data = validated_data.pop("items", [])

        with transaction.atomic():
            shipment = Shipment.objects.create(**validated_data)

            if shipment_items_data:
                items = [
                    ShipmentItem(shipment=shipment, **item_data)
                    for item_data in shipment_items_data
                ]
                ShipmentItem.objects.bulk_create(items)

            if place_in_shipstation:
                if not create_shipstation_order_for_shipment(shipment):
                    raise serializers.ValidationError(
                        {
                            "place_in_shipstation": (
                                "Failed to create shipment in ShipStation."
                            )
                        }
                    )

        return shipment

    def update(self, instance, validated_data):
        shipment_items_data = validated_data.pop("items", None)

        for attr, value in validated_data.items():
            setattr(instance, attr, value)
        instance.save()

        if (
            shipment_items_data is not None
            and instance.status == ShipmentStatusChoices.PENDING
        ):
            self._upsert_shipment_items(instance, shipment_items_data)

        return instance

    def _upsert_shipment_items(self, instance, items_data):
        # Handle empty list - delete all items
        if items_data == []:
            ShipmentItem.objects.filter(shipment=instance).delete()
            return

        existing_items: dict[int, ShipmentItem] = instance.items.in_bulk()
        to_update: list[ShipmentItem] = []
        to_create: list[ShipmentItem] = []

        for item in items_data:
            if existing_item := next(
                filter(
                    lambda x: x.product_id == item.get("product_id"),
                    existing_items.values(),
                ),
                None,
            ):
                existing_item.quantity = item.get("quantity", existing_item.quantity)
                existing_item.unit_price = item.get(
                    "unit_price", existing_item.unit_price
                )
                existing_item.total_price = item.get(
                    "total_price", existing_item.total_price
                )
                to_update.append(existing_item)
                existing_items.pop(existing_item.id)
            else:
                to_create.append(ShipmentItem(**item | {"shipment": instance}))

        ShipmentItem.objects.bulk_create(to_create)
        if to_update:
            ShipmentItem.objects.bulk_update(
                to_update,
                fields=["quantity", "unit_price", "total_price", "updated_at"],
            )

        ShipmentItem.objects.filter(id__in=existing_items.keys()).delete()


class ShipmentMiniSerializer(BaseModelSerializer):
    class Meta:
        model = Shipment
        fields = ["id", "tracking_number", "status", "ship_via"]


class RestockSuggestionSerializer(BaseModelSerializer):
    client_name = serializers.CharField(source="client.name", read_only=True)
    client_email = serializers.EmailField(source="client.email", read_only=True)
    items = serializers.ListField(child=serializers.DictField())

    representor_serializers = {"customer_order": OrderMiniSerializer}

    class Meta:
        model = RestockSuggestion
        fields = "__all__"
        read_only_fields = [
            "pending_at",
            "review_at",
            "approved_at",
            "rejected_at",
            "email_sent_at",
            "approved_with_edits_at",
        ]

    @transaction.atomic
    def update(self, instance, validated_data):
        return super().update(instance, validated_data)
