from django.db import transaction
from django.db.models import Sum
from django.utils import timezone
from rest_framework import serializers

from app.utils.serializers import BaseModelSerializer
from client.constants import RestockSuggestionStatusChoices
from client.models import RestockSuggestion, RestockSuggestionItem
from client.serializers.order import OrderMiniSerializer
from client.services.hattie_b import (
    create_restock_suggestions_from_pmix_csv as hattie_b_create_restock_suggestions_from_pmix_csv,
)
from client.services.restock_suggestion import upsert_restock_items
from inventory.models import Product
from user.constants import UserRoleChoices


def _product_image_url(product: Product | None, request) -> str | None:
    if not product or not product.image:
        return None
    image_url = product.image.url
    if request:
        return request.build_absolute_uri(image_url)
    return image_url


def _product_quantity_available(product: Product | None) -> int:
    if product is None:
        return 0
    annotated = getattr(product, "quantity_available", None)
    if annotated is not None:
        return int(annotated or 0)
    locations = list(product.inventory_locations.all())
    if locations:
        total = sum(int(location.quantity or 0) for location in locations)
    else:
        total = int(
            product.inventory_locations.aggregate(total=Sum("quantity"))["total"] or 0
        )
    return max(0, total - int(product.reserved_quantity or 0))


class RestockSuggestionItemSerializer(BaseModelSerializer):
    """Nested / standalone restock line. Payload keys match the old JSON items."""

    id = serializers.IntegerField(required=False)
    product_id = serializers.PrimaryKeyRelatedField(
        source="product",
        queryset=Product.objects.all(),
        required=False,
        allow_null=True,
    )
    product = serializers.SerializerMethodField()
    quantity_reserved = serializers.IntegerField(read_only=True)
    image = serializers.SerializerMethodField()

    class Meta:
        model = RestockSuggestionItem
        fields = [
            "id",
            "restock_suggestion",
            "ordering",
            "product_id",
            "product",
            "toast_product_identifier",
            "product_name",
            "image",
            "quantity_sold",
            "quantity_suggested",
            "quantity_accepted",
            "minimum_order_quantity",
            "quantity_reserved",
            "gross_amount",
            "is_active",
            "reject_reason",
        ]
        extra_kwargs = {
            "restock_suggestion": {"read_only": True},
        }

    def get_image(self, obj: RestockSuggestionItem) -> str | None:
        return _product_image_url(obj.product, self.context.get("request")) or obj.image

    def get_product(self, obj: RestockSuggestionItem) -> dict | None:
        product = obj.product
        if product is None:
            return None
        image_url = _product_image_url(product, self.context.get("request"))
        return {
            "id": product.id,
            "name": product.name,
            "display_name": product.display_name,
            "minimum_order_quantity": product.minimum_order_quantity,
            "quantity_available": _product_quantity_available(product),
            "image": image_url,
        }


class RestockSuggestionListItemSerializer(BaseModelSerializer):
    """Slim line used on the suggestion list endpoint."""

    product_id = serializers.IntegerField(read_only=True, allow_null=True)
    quantity_reserved = serializers.IntegerField(read_only=True)

    class Meta:
        model = RestockSuggestionItem
        fields = [
            "id",
            "product_id",
            "toast_product_identifier",
            "product_name",
            "quantity_sold",
            "quantity_suggested",
            "quantity_accepted",
            "minimum_order_quantity",
            "quantity_reserved",
            "gross_amount",
            "is_active",
            "reject_reason",
            "image",
        ]
        read_only_fields = fields


class RestockSuggestionListSerializer(BaseModelSerializer):
    client_name = serializers.CharField(source="client.name", read_only=True)
    client_email = serializers.EmailField(source="client.email", read_only=True)
    items = RestockSuggestionListItemSerializer(many=True, read_only=True)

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
    items = RestockSuggestionItemSerializer(many=True, required=False)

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

    def _item_rows(self, items) -> list[dict] | None:
        if items is None:
            return None
        return [dict(row) if not isinstance(row, dict) else row for row in items]

    @transaction.atomic
    def create(self, validated_data):
        items = self._item_rows(validated_data.pop("items", None))
        instance = super().create(validated_data)
        if items is not None:
            upsert_restock_items(instance, items)
        return instance

    @transaction.atomic
    def update(self, instance, validated_data):
        items = self._item_rows(validated_data.pop("items", None))
        # Apply line edits first so an approve/reject in the same request sees
        # the latest quantities. Rejection/approval hooks then transfer/release.
        if items is not None:
            upsert_restock_items(instance, items)
        return super().update(instance, validated_data)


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
        return RestockSuggestionListSerializer(
            RestockSuggestion.objects.with_items().filter(
                pk__in=[suggestion.pk for suggestion in created_data]
            ),
            many=True,
        ).data
