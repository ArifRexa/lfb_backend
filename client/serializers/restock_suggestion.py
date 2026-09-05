from django.db import transaction
from django.db.models import F, Sum
from django.utils import timezone
from rest_framework import serializers

from app.utils.serializers import BaseModelSerializer
from client.constants import RestockSuggestionStatusChoices
from client.models import RestockSuggestion
from client.serializers.order import OrderMiniSerializer
from client.services.hattie_b import (
    create_restock_suggestions_from_pmix_csv as hattie_b_create_restock_suggestions_from_pmix_csv,
)
from client.services.restock_suggestion import (
    ACTIVE_RESTOCK_STATUSES,
    release_restock_item_reservations,
    sync_restock_item_reservations,
)
from inventory.models import Product
from user.constants import UserRoleChoices


class RestockSuggestionListSerializer(BaseModelSerializer):
    client_name = serializers.CharField(source="client.name", read_only=True)
    client_email = serializers.EmailField(source="client.email", read_only=True)

    class Meta:
        model = RestockSuggestion
        fields = [
            "id",
            "client_name",
            "client_email",
            "status",
            "created_at",
            "items",
            "date",
        ]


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
            items = sync_restock_item_reservations(instance, items)
            validated_data["items"] = items

        # Rejection releases the location-level holds here. Approval is handled
        # by RestockSuggestion.on_status_approved, which transfers the holds to
        # the created customer order items instead of releasing them.
        if new_status == RestockSuggestionStatusChoices.REJECTED:
            items_to_release = (
                validated_data["items"] if "items" in validated_data else instance.items
            )
            validated_data["items"] = release_restock_item_reservations(
                instance, items_to_release
            )

        return super().update(instance, validated_data)

    def _get_product_for_items(self, items):
        product_ids = [item["product_id"] for item in items]

        return (
            Product.objects.filter(id__in=product_ids)
            .annotate(
                total_quantity=Sum("inventory_locations__quantity"),
                quantity_available=F("total_quantity") - F("reserved_quantity"),
            )
            .distinct()
            .in_bulk()
        )

    def _get_product_image_url(self, product: Product) -> str | None:
        if not product.image:
            return None
        image_url = product.image.url
        request = self.context.get("request")
        if request:
            return request.build_absolute_uri(image_url)
        return image_url

    def to_representation(self, instance):
        data = super().to_representation(instance)
        items = data.get("items", [])
        products = self._get_product_for_items(items)
        for item in items:
            inv_product = products.get(item.get("product_id"))
            if inv_product:
                image_url = self._get_product_image_url(inv_product)
                item["image"] = image_url
                item["product"] = {
                    "id": inv_product.id,
                    "name": inv_product.name,
                    "display_name": inv_product.display_name,
                    "minimum_order_quantity": inv_product.minimum_order_quantity,
                    "quantity_available": inv_product.quantity_available or 0,
                    "image": image_url,
                }
            else:
                item["product"] = None
        return data


class SalesReportUploadSerializer(serializers.Serializer):
    file = serializers.FileField(
        required=True,
        help_text="Hattie B's sales report in .xlsx or .csv format.",
    )
    date = serializers.DateField(
        required=False,
        help_text="Date of the sales report. If not provided, the current date will be used.",
        default=timezone.localdate(),
    )

    def validate_file(self, value):
        if not value.name.lower().endswith((".csv")):
            raise serializers.ValidationError("File must have .csv extension.")
        if value.size > 10 * 1024 * 1024:
            raise serializers.ValidationError("File size must not exceed 10 MB.")
        return value

    def validate_date(self, value):
        if RestockSuggestion.objects.filter(
            date__week=value.isocalendar().week, date__year=value.year
        ).exists():
            raise serializers.ValidationError(
                "Restock suggestions for this week already exist. Please delete the existing suggestions and try again."
            )
        return value

    def create(self, validated_data):
        uploaded_file = validated_data["file"]
        created_data = hattie_b_create_restock_suggestions_from_pmix_csv(
            uploaded_file, date=validated_data["date"]
        )
        return RestockSuggestionListSerializer(created_data, many=True).data
