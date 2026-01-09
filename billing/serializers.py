from rest_framework import serializers
from app.utils.serializers import BaseModelSerializer
from billing.models import Bill, BillVendorInvoice
from user.serializers import UserBasicInfoSerializer
from typing import List


class BillSerializer(BaseModelSerializer):
    """Full Bill serializer with all fields."""

    client_details = UserBasicInfoSerializer(source="client", read_only=True)

    class Meta:
        model = Bill
        fields = "__all__"
        read_only_fields = [
            "code",
            "bill_date",
            "draft_at",
            "approved_at",
            "sent_at",
            "paid_at",
            "cancelled_at",
            "overdue_at",
            "mailed_at",
        ]


class BillListSerializer(BaseModelSerializer):
    """Lightweight serializer for list views."""

    client_name = serializers.CharField(source="client.name", read_only=True)
    project_name = serializers.CharField(source="project.name", read_only=True)
    order_code = serializers.IntegerField(source="order.code", read_only=True)
    purchase_order_code = serializers.IntegerField(source="purchase_order.code", read_only=True)

    class Meta:
        model = Bill
        fields = [
            "id",
            "code",
            "client",
            "client_name",
            "project",
            "project_name",
            "order",
            "order_code",
            "purchase_order",
            "purchase_order_code",
            "total_amount",
            "status",
            "bill_date",
            "due_date",
            "is_mailed",
        ]


class BillCreateSerializer(BaseModelSerializer):
    """Serializer for creating bills."""

    class Meta:
        model = Bill
        fields = [
            "client",
            "project",
            "order",
            "purchase_order",
            "line_items",
            "subtotal",
            "tax_type",
            "tax_rate",
            "tax_amount",
            "total_amount",
            "due_date",
            "notes",
        ]

    def validate(self, attrs):
        """Validate that at least client is provided."""
        if not attrs.get("client"):
            raise serializers.ValidationError("Client is required")
        return attrs


class BillUpdateSerializer(BaseModelSerializer):
    """Serializer for updating bills."""

    class Meta:
        model = Bill
        fields = [
            "line_items",
            "subtotal",
            "tax_type",
            "tax_rate",
            "tax_amount",
            "total_amount",
            "due_date",
            "notes",
            "status",
            "is_mailed",
        ]


class BulkCreateBillsRequestSerializer(serializers.Serializer):
    """Request serializer for bulk creating bills."""

    bills = BillCreateSerializer(many=True, help_text="Array of bills to create")
    vendor_invoice_asset_ids = serializers.ListField(
        child=serializers.IntegerField(),
        required=False,
        help_text="Optional: Array of Asset IDs (vendor invoice PDFs) to link to ALL bills"
    )

    def validate_bills(self, value):
        """Validate that bills array is not empty."""
        if not value:
            raise serializers.ValidationError("At least one bill is required")
        return value


class BillValidationErrorSerializer(serializers.Serializer):
    """Serializer for individual bill validation errors."""

    index = serializers.IntegerField(help_text="Index of the bill in the array")
    data = serializers.JSONField(help_text="The bill data that failed validation")
    errors = serializers.JSONField(help_text="Validation error details")


class BulkCreateBillsResponseSerializer(serializers.Serializer):
    """Response serializer for successful bulk bill creation."""

    success = serializers.BooleanField(help_text="Whether the operation was successful")
    created_count = serializers.IntegerField(help_text="Number of bills created")
    bills = BillSerializer(many=True, help_text="Array of created bills with full details")


class BulkCreateBillsErrorResponseSerializer(serializers.Serializer):
    """Response serializer for bulk bill creation errors."""

    success = serializers.BooleanField(default=False, help_text="Operation failed")
    error = serializers.CharField(help_text="Error message")
    invalid_bills = BillValidationErrorSerializer(
        many=True,
        required=False,
        help_text="Details of bills that failed validation"
    )
    valid_count = serializers.IntegerField(
        required=False,
        help_text="Number of bills that passed validation"
    )
    invalid_count = serializers.IntegerField(
        required=False,
        help_text="Number of bills that failed validation"
    )


class VendorInvoiceAssetSerializer(serializers.Serializer):
    """Serializer for vendor invoice asset details."""

    id = serializers.IntegerField(read_only=True)
    file_url = serializers.URLField(read_only=True)
    file_type = serializers.CharField(read_only=True)
    asset_type = serializers.CharField(read_only=True)
    details = serializers.CharField(read_only=True)
    tags = serializers.ListField(child=serializers.CharField(), read_only=True)
    created_at = serializers.DateTimeField(read_only=True)
