from django.contrib.auth import get_user_model
from django.db import transaction
from rest_framework import serializers

from app.utils.serializers import BaseModelSerializer
from client.constants import RestockSuggestionStatusChoices
from client.models import (
    AdditionalStoreInfo,
    BrandKit,
    Company,
    Order,
    RestockSuggestion,
    clientAdditionalRole,
)
from client.serializers.order import (
    OrderItemSerializer,
    OrderMiniSerializer,
    OrderSerializer,
)
from client.serializers.shipment import (
    ShipmentItemSerializer,
    ShipmentMiniSerializer,
    ShipmentSerializer,
)
from client.services.hattie_b import (
    create_restock_suggestions_from_pmix_csv as hattie_b_create_restock_suggestions_from_pmix_csv,
)
from client.services.restock_suggestion import (
    ACTIVE_RESTOCK_STATUSES,
    release_restock_item_reservations,
    sync_restock_item_reservations,
)
from project.constants import TaskStatusChoices
from project.models import Project, Task
from project.serializers.project import ProjectSerializer
from user.constants import UserRoleChoices
from user.serializers import UserBasicInfoSerializer

__all__ = [
    "AdditionalStoreInfoSerializer",
    "SalesReportUploadSerializer",
    "BrandKitSerializer",
    "ClientAdditionalRoleSerializer",
    "CompanySerializer",
    "ClientProfilePublicSerializer",
    "BrandKitPublicSerializer",
    "OrderItemSerializer",
    "OrderSerializer",
    "OrderMiniSerializer",
    "ClientProjectSerializer",
    "ClientDetailsSerializer",
    "ClientProjectTaskTimerElapsedSerializer",
    "ShipmentItemSerializer",
    "ShipmentSerializer",
    "ShipmentMiniSerializer",
    "RestockSuggestionSerializer",
]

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
        if not value.name.lower().endswith((".csv")):
            raise serializers.ValidationError("File must have .csv extension.")
        if value.size > 10 * 1024 * 1024:
            raise serializers.ValidationError("File size must not exceed 10 MB.")
        return value

    def create(self, validated_data):
        uploaded_file = validated_data["file"]
        created_data = hattie_b_create_restock_suggestions_from_pmix_csv(uploaded_file)
        return RestockSuggestionSerializer(created_data, many=True).data


class BrandKitSerializer(BaseModelSerializer):
    class Meta:
        model = BrandKit
        fields = "__all__"


class ClientAdditionalRoleSerializer(BaseModelSerializer):
    class Meta:
        model = clientAdditionalRole
        fields = [
            "id",
            "role",
            "permission",
            "is_active",
            "created_at",
            "updated_at",
        ]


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


class RestockSuggestionSerializer(BaseModelSerializer):
    client_name = serializers.CharField(source="client.name", read_only=True)
    client_email = serializers.EmailField(source="client.email", read_only=True)
    items = serializers.ListField(child=serializers.DictField())

    representor_serializers = {"customer_order": OrderMiniSerializer}

    class Meta:
        model = RestockSuggestion
        fields = "__all__"
        read_only_fields = [
            "customer_order",
            "pending_at",
            "review_at",
            "approved_at",
            "rejected_at",
            "email_sent_at",
        ]

    def validate_status(self, value):
        request = self.context.get("request")
        # if the user is a client, company admin, or company manager, the approval status becomes client approved
        if (
            request
            and request.user
            and request.user.role
            in [
                UserRoleChoices.CLIENT,
                UserRoleChoices.COMPANY_ADMIN,
                UserRoleChoices.COMPANY_MANAGER,
            ]
        ):
            if value == RestockSuggestionStatusChoices.APPROVED:
                return RestockSuggestionStatusChoices.CLIENT_APPROVED
        return value

    @transaction.atomic
    def update(self, instance, validated_data):
        items = validated_data.get("items")
        new_status = validated_data.get("status", instance.status)

        if items is not None and instance.status in ACTIVE_RESTOCK_STATUSES:
            items = sync_restock_item_reservations(instance.items, items)
            validated_data["items"] = items

        if new_status in {
            RestockSuggestionStatusChoices.APPROVED,
            RestockSuggestionStatusChoices.REJECTED,
        }:
            items_to_release = (
                validated_data["items"]
                if "items" in validated_data
                else instance.items
            )
            validated_data["items"] = release_restock_item_reservations(
                items_to_release
            )

        return super().update(instance, validated_data)
