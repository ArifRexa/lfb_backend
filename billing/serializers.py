from billing.utils import get_po_entries_for_invoice_po_line
from purchase_order.constants import VendorTypeChoices
from project.serializers.task import TaskMiniSerializer
from purchase_order.serializers.order import OrderMiniSerializer as POMiniSerializer
from client.serializers import ShipmentMiniSerializer
from django.db.models import When, Case, Sum, F, DecimalField, Value
from django.db.models.functions import Round, Coalesce, Concat
from decimal import Decimal
import pandas as pd
from collections import defaultdict
from rest_framework import serializers
from app.utils.serializers import BaseModelSerializer, ContentTypeByNameSerializer
from billing.models import (
    Bill,
    Invoice,
    InvoiceAdditionalFeeLine,
    InvoiceAsset,
    InvoicePOLine,
    InvoicePayment,
    InvoiceProductLineItem,
    InvoiceShipmentLine,
    InvoiceTaskLine,
    InvoiceVendorServiceLine,
    PayableBill,
    ProjectTimeTrackerLine,
)
from client.constants import ClientBillingTypeChoices
from client.models import OrderItem
from inventory.serializers import (
    ProductOnlyMiniSerializer,
    ProductVariantOnlyMiniSerializer,
)
from library.serializers import AssetSerializer
from purchase_order.models import OrderItem as POItem
from project.models import Project
from project.serializers.project import ProjectMiniSerializer
from purchase_order.serializers.vendor import (
    MiniVendorServiceSerializer,
    VendorMiniSerializer,
)
from user.serializers import UserBasicInfoSerializer
from project.serializers.project import ProjectMiniSerializer
from purchase_order.serializers.vendor import (
    MiniVendorServiceSerializer,
    VendorMiniSerializer,
)
from user.serializers import UserBasicInfoSerializer
from user.serializers.address import AddressSerializer
from rest_framework.exceptions import ValidationError


class BillSerializer(BaseModelSerializer):
    """Full Bill serializer with all fields."""

    representor_serializers = {"project": ProjectMiniSerializer}

    client_details = UserBasicInfoSerializer(source="client", read_only=True)
    ship_to_address_details = AddressSerializer(
        source="ship_to_address", read_only=True
    )
    billing_address_details = AddressSerializer(
        source="billing_address", read_only=True
    )
    purchase_orders_details = serializers.SerializerMethodField(read_only=True)

    def get_purchase_orders_details(self, obj):
        """Get detailed information about purchase orders."""
        pos = obj.purchase_orders.select_related("vendor", "project", "client").all()
        return [
            {
                "id": po.id,
                "code": po.code,
                "order_date": str(po.order_date) if po.order_date else None,
                "due_date": str(po.due_date) if po.due_date else None,
                "vendor": {
                    "id": po.vendor.id if po.vendor else None,
                    "name": po.vendor.name if po.vendor else None,
                    "vendor_type": po.vendor.vendor_type
                    if po.vendor and hasattr(po.vendor, "vendor_type")
                    else None,
                }
                if po.vendor
                else None,
                "project": {
                    "id": po.project.id if po.project else None,
                    "name": po.project.name if po.project else None,
                }
                if po.project
                else None,
                "client": {
                    "id": po.client.id if po.client else None,
                    "name": po.client.name if po.client else None,
                }
                if po.client
                else None,
            }
            for po in pos
        ]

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
            "deposited_at",
            "mailed_at",
        ]


class BillListSerializer(BaseModelSerializer):
    """Lightweight serializer for list views."""

    client_name = serializers.CharField(source="client.name", read_only=True)
    project_name = serializers.CharField(source="project.name", read_only=True)
    order_code = serializers.IntegerField(source="order.code", read_only=True)
    purchase_order_codes = serializers.SerializerMethodField(read_only=True)
    purchase_orders_details = serializers.SerializerMethodField(read_only=True)
    ship_to_address_details = AddressSerializer(
        source="ship_to_address", read_only=True
    )
    billing_address_details = AddressSerializer(
        source="billing_address", read_only=True
    )

    def get_purchase_order_codes(self, obj):
        """Get list of purchase order codes."""
        return list(obj.purchase_orders.values_list("code", flat=True))

    def get_purchase_orders_details(self, obj):
        """Get detailed information about purchase orders."""
        pos = obj.purchase_orders.select_related("vendor").all()
        return [
            {
                "id": po.id,
                "code": po.code,
                "vendor_name": po.vendor.name if po.vendor else None,
            }
            for po in pos
        ]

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
            "purchase_orders",
            "purchase_order_codes",
            "purchase_orders_details",
            "ship_to_address",
            "ship_to_address_details",
            "billing_address",
            "billing_address_details",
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
            "purchase_orders",
            "ship_to_address",
            "billing_address",
            "line_items",
            "subtotal",
            "tax_type",
            "tax_value",
            "tax_total",
            "discount_type",
            "discount_value",
            "discount_total",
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
            "purchase_orders",
            "ship_to_address",
            "billing_address",
            "line_items",
            "subtotal",
            "tax_type",
            "tax_value",
            "tax_total",
            "discount_type",
            "discount_value",
            "discount_total",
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
        help_text="Optional: Array of Asset IDs (vendor invoice PDFs) to link to ALL bills",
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
    bills = BillSerializer(
        many=True, help_text="Array of created bills with full details"
    )


class BulkCreateBillsErrorResponseSerializer(serializers.Serializer):
    """Response serializer for bulk bill creation errors."""

    success = serializers.BooleanField(default=False, help_text="Operation failed")
    error = serializers.CharField(help_text="Error message")
    invalid_bills = BillValidationErrorSerializer(
        many=True, required=False, help_text="Details of bills that failed validation"
    )
    valid_count = serializers.IntegerField(
        required=False, help_text="Number of bills that passed validation"
    )
    invalid_count = serializers.IntegerField(
        required=False, help_text="Number of bills that failed validation"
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


class BillMiniSerializer(BaseModelSerializer):
    representor_serializers = {"client": UserBasicInfoSerializer}

    class Meta:
        model = Bill
        fields = ["id", "code", "client", "total_amount", "bill_date", "status"]


class BillableProjectSerializer(BaseModelSerializer):
    client = UserBasicInfoSerializer()
    billing_type = serializers.ReadOnlyField(source="computed_billing_type")
    billing_type_display = serializers.SerializerMethodField()
    billable_amount = serializers.ReadOnlyField(source="computed_billing_amount")
    latest_invoice = BillMiniSerializer(read_only=True)
    related_tasks = serializers.ListField(read_only=True)
    # def get_billable_amount(self, obj):
    #     if obj.client.billing_type == ClientBillingTypeChoices.RETAINER:
    #         return obj.client.retainer_amount

    def get_billing_type_display(self, obj):
        return obj.get_billing_type_display() or obj.client.get_billing_type_display()

    class Meta:
        model = Project
        fields = [
            "id",
            "code",
            "name",
            "client",
            "billing_amount",
            "billable_amount",
            "billing_type",
            "billing_type_display",
            "latest_invoice",
            "related_tasks",
        ]


class PayableBillSerializer(BaseModelSerializer):
    total_amount = serializers.DecimalField(
        max_digits=16, decimal_places=2, read_only=True
    )
    content_type = ContentTypeByNameSerializer(required=False)

    class Meta:
        model = PayableBill
        fields = "__all__"


class BillableOrderItemSerializer(BaseModelSerializer):
    from inventory.serializers import MiniProductSerializer

    product = MiniProductSerializer()

    unit_cost_breakdown = serializers.SerializerMethodField()

    def get_unit_cost_breakdown(self, instance):
        result = []

        qs = instance.purchase_order_items.annotate(
            vendor_name=F("order__vendor__name"),
            po_id=F("order_id"),
            po_code=F("order__code"),
            po_service_type=F("order__vendor__vendor_type"),
            item_name=Coalesce(
                Case(
                    When(
                        po_service_type="product",
                        then=Concat(
                            F("product__parent__name"),
                            Value(" "),
                            F("product__name"),
                            Value("-"),
                            F("color"),
                        ),
                    ),
                    When(
                        po_service_type="service",
                        then=F("order__vendor_services__vendor_service__name"),
                    ),
                    When(
                        po_service_type="other",
                        then=F("order__vendor_services__vendor_service__name"),
                    ),
                ),
                Value("Untitled"),
            ),
            total_po_quantity=Sum("order__items__quantity"),
            total_po_cost=Case(
                When(po_service_type="product", then=F("amount")),
                When(
                    po_service_type="service",
                    then=Sum("order__vendor_services__amount"),
                ),
                When(
                    po_service_type="other", then=Sum("order__vendor_services__amount")
                ),
            ),
            total_po_delivery_charge=F("order__shipping_cost"),
            total_po_tax=F("order__tax_amount"),
            po_item_unit_cost=Round(
                Coalesce(
                    Case(
                        When(po_service_type="product", then=F("unit_cost")),
                        default=F("total_po_cost") / F("total_po_quantity"),
                    ),
                    0,
                    output_field=DecimalField(max_digits=16, decimal_places=2),
                ),
                2,
            ),
            shipping_cost_per_unit=Round(
                F("total_po_delivery_charge") / F("total_po_quantity"), 2
            ),
            tax_per_unit=Round(F("total_po_tax") / F("total_po_quantity"), 2),
            calculated_unit_cost=Round(
                F("po_item_unit_cost")
                + F("shipping_cost_per_unit")
                + F("tax_per_unit"),
                2,
            ),
        ).values(
            "id",
            "quantity",
            "vendor_name",
            "item_name",
            "po_id",
            "po_service_type",
            "total_po_quantity",
            "total_po_cost",
            "total_po_delivery_charge",
            "total_po_tax",
            "po_item_unit_cost",
            "shipping_cost_per_unit",
            "tax_per_unit",
            "calculated_unit_cost",
        )
        if qs:
            df = pd.DataFrame(qs)
            for service_type, group in df.groupby("po_service_type"):
                total_quantity = group["quantity"].mean()
                if service_type == "product":
                    actual_unit_cost = group["calculated_unit_cost"].mean()
                else:
                    actual_unit_cost = group["calculated_unit_cost"].sum()
                result.append(
                    {
                        "service_type": service_type,
                        "unit_cost": round(Decimal(actual_unit_cost), 2),
                        "quantity": total_quantity,
                        "entries": group.to_dict("records"),
                    }
                )
            calculated_unit_cost = round(sum([item["unit_cost"] for item in result]), 2)
            final_result = {"unit_cost": calculated_unit_cost, "groups": result}
            return final_result
        return {}

    class Meta:
        model = OrderItem
        fields = "__all__"

    def to_representation(self, instance):
        data = super().to_representation(instance)
        data["unit_cost"] = data.get("unit_cost_breakdown", {}).get("unit_cost", 0)
        return data


class InvoiceTaskLineSerializer(BaseModelSerializer):
    id = serializers.IntegerField(required=False)
    amount = serializers.DecimalField(max_digits=16, decimal_places=2, read_only=True)

    representor_serializers = {"task": TaskMiniSerializer}

    class Meta:
        model = InvoiceTaskLine
        exclude = ["invoice"]
        extra_kwargs = {"task": {"validators": []}}


class InvoiceVendorServiceLineSerializer(BaseModelSerializer):
    id = serializers.IntegerField(required=False)

    representor_serializers = {
        "vendor": VendorMiniSerializer,
        "vendor_service": MiniVendorServiceSerializer,
    }

    class Meta:
        model = InvoiceVendorServiceLine
        exclude = ["invoice"]


class InvoiceAdditionalFeeLineSerializer(BaseModelSerializer):
    id = serializers.IntegerField(required=False)
    amount = serializers.DecimalField(max_digits=16, decimal_places=2, read_only=True)

    class Meta:
        model = InvoiceAdditionalFeeLine
        exclude = ["invoice"]


class ProjectTrackerLineSerializer(BaseModelSerializer):
    id = serializers.IntegerField(required=False)
    amount = serializers.DecimalField(max_digits=16, decimal_places=2, read_only=True)

    class Meta:
        model = ProjectTimeTrackerLine
        exclude = ["invoice"]


class InvoiceProductSubLineItemSerializer(BaseModelSerializer):
    class BillingCOItemMiniSerializer(BaseModelSerializer):
        class Meta:
            model = OrderItem
            fields = [
                "id",
                "quantity",
                "delivered_quantity",
                "color",
                "unit_cost",
                "unit_price",
            ]

    id = serializers.IntegerField(required=False)
    amount = serializers.DecimalField(max_digits=16, decimal_places=2, read_only=True)
    representor_serializers = {
        "product": ProductVariantOnlyMiniSerializer,
        "ref_co_item": BillingCOItemMiniSerializer,
    }

    class Meta:
        model = InvoiceProductLineItem
        exclude = ["invoice", "is_taxable", "description", "parent"]


class InvoiceProductLineItemSerializer(BaseModelSerializer):
    id = serializers.IntegerField(required=False)
    sub_lines = InvoiceProductSubLineItemSerializer(many=True)
    amount = serializers.DecimalField(max_digits=16, decimal_places=2, read_only=True)
    representor_serializers = {"product": ProductOnlyMiniSerializer}

    class Meta:
        model = InvoiceProductLineItem
        exclude = [
            "invoice",
            "parent",
            "ref_co_item",
        ]
        read_only_fields = [
            "quantity",
            "unit_price",
            "product",
        ]


class InvoicePOLineSerializer(BaseModelSerializer):
    id = serializers.IntegerField(required=False)
    amount = serializers.DecimalField(max_digits=16, decimal_places=2, read_only=True)
    entries = serializers.SerializerMethodField()
    items = serializers.ListField(
        child=serializers.IntegerField(min_value=1),
        required=False,
        allow_empty=True,
        write_only=True,
    )
    services = serializers.ListField(
        child=serializers.IntegerField(min_value=1),
        required=False,
        allow_empty=True,
        write_only=True,
    )
    representor_serializers = {"purchase_order": POMiniSerializer}

    def get_entries(self, obj):
        # return get_po_entries_for_invoice_po_line(obj)
        return []

    class Meta:
        model = InvoicePOLine
        exclude = ["invoice"]


class InvoiceShipmentLineSerializer(BaseModelSerializer):
    id = serializers.IntegerField(required=False)

    representor_serializers = {"shipment": ShipmentMiniSerializer}

    class Meta:
        model = InvoiceShipmentLine
        exclude = ["invoice"]


class InvoiceSerializer(BaseModelSerializer):
    code = serializers.CharField(read_only=True)
    amount_paid = serializers.ReadOnlyField()

    product_lines = InvoiceProductLineItemSerializer(
        many=True, required=False, allow_null=True, allow_empty=True
    )
    vendor_service_lines = InvoiceVendorServiceLineSerializer(
        many=True, required=False, allow_null=True, allow_empty=True
    )
    additional_fee_lines = InvoiceAdditionalFeeLineSerializer(
        many=True, required=False, allow_null=True, allow_empty=True
    )
    project_tracker_lines = ProjectTrackerLineSerializer(
        many=True, required=False, allow_null=True, allow_empty=True
    )
    task_lines = InvoiceTaskLineSerializer(
        many=True, required=False, allow_null=True, allow_empty=True
    )
    purchase_order_lines = InvoicePOLineSerializer(
        many=True, required=False, allow_null=True, allow_empty=True
    )
    shipment_lines = InvoiceShipmentLineSerializer(
        many=True, required=False, allow_null=True, allow_empty=True
    )

    tax_total = serializers.DecimalField(
        max_digits=16, decimal_places=2, read_only=True
    )
    discount_total = serializers.DecimalField(
        max_digits=16, decimal_places=2, read_only=True
    )
    total_amount = serializers.DecimalField(
        max_digits=16, decimal_places=2, read_only=True
    )

    representor_serializers = {
        "project": ProjectMiniSerializer,
        "ship_to_address": AddressSerializer,
        "billing_address": AddressSerializer,
    }
    # read_only_fields = ["qbo_id", "code"]

    class Meta:
        model = Invoice
        fields = "__all__"
        read_only_fields = ["qbo_id", "code"]

    def to_representation(self, instance):
        """
        Keep write format unchanged, but return purchase order lines grouped by PO so
        frontend sees one PO with multiple groups.
        """
        data = super().to_representation(instance)
        po_lines = data.get("purchase_order_lines") or []
        if not po_lines:
            return data

        grouped_by_po = {}
        for line in po_lines:
            po = line.get("purchase_order")
            po_id = po.get("id") if isinstance(po, dict) else po
            if po_id is None:
                continue

            if po_id not in grouped_by_po:
                grouped_by_po[po_id] = {
                    "purchase_order": po,
                    "groups": [],
                }

            line_data = dict(line)
            line_data.pop("purchase_order", None)
            grouped_by_po[po_id]["groups"].append(line_data)

        data["purchase_order_lines"] = list(grouped_by_po.values())
        return data

    def _add_product_lines(self, invoice, data: list):
        if not data:
            return

        to_create_lines = []
        to_create_sub_lines = []
        for index, entry in enumerate(data):
            entry_data = entry.copy()
            _is_product_added = False
            _sub_lines = entry_data.pop("sub_lines", [])

            if not _sub_lines:
                raise ValidationError(f"sub-line missing for item at index: {index}")

            total_qty = 0
            total_price = 0
            total_cost = 0

            parent_line = InvoiceProductLineItem(invoice=invoice, **entry_data)

            for sub_line_entry in _sub_lines:
                sub_line_item = sub_line_entry.copy()
                qty = sub_line_item.get("quantity", 1)
                unit_price = sub_line_item.get("unit_price", 0)
                unit_cost = sub_line_item.get("unit_cost", 0)

                if not _is_product_added:
                    parent_line.product = (
                        sub_line_item.get("product").parent
                        if sub_line_item.get("product").parent
                        else sub_line_item.get("product")
                    )
                    _is_product_added = True

                sub_line = InvoiceProductLineItem(
                    parent=parent_line, invoice=invoice, **sub_line_item
                )
                total_qty += qty
                total_price += unit_price * qty
                total_cost += qty * unit_cost
                to_create_sub_lines.append(sub_line)

            parent_line.quantity = total_qty

            if total_qty:
                parent_line.unit_price = total_price / total_qty
                parent_line.unit_cost = total_cost / total_qty
            else:
                parent_line.unit_price = 0
                parent_line.unit_cost = 0
            to_create_lines.append(parent_line)

        InvoiceProductLineItem.objects.bulk_create(to_create_lines)
        InvoiceProductLineItem.objects.bulk_create(to_create_sub_lines)

    def _add_vendor_service_lines(self, invoice, data: list):
        return InvoiceVendorServiceLine.objects.bulk_create(
            [InvoiceVendorServiceLine(invoice=invoice, **entry) for entry in data]
        )

    def _add_additional_fee_lines(self, invoice, data: list):
        return InvoiceAdditionalFeeLine.objects.bulk_create(
            [InvoiceAdditionalFeeLine(invoice=invoice, **entry) for entry in data]
        )

    def _add_project_tracker_lines(self, invoice, data: list):
        return ProjectTimeTrackerLine.objects.bulk_create(
            [ProjectTimeTrackerLine(invoice=invoice, **entry) for entry in data]
        )

    def _add_task_lines(self, invoice, data: list):
        return InvoiceTaskLine.objects.bulk_create(
            [InvoiceTaskLine(**i | {"invoice": invoice}) for i in data]
        )

    def _update_product_lines(self, instance, product_lines: list):
        if product_lines is None:
            return

        to_create_lines = []
        to_update_lines = []
        to_delete_lines = []

        to_create_sub_lines = []
        to_update_sub_lines = []
        to_delete_sub_lines = []

        existing_product_lines = instance.product_lines.filter(
            parent__isnull=True
        ).in_bulk()

        for index, item in enumerate(product_lines):
            item_data = item.copy()
            sub_lines = item_data.pop("sub_lines", [])
            existing_sub_lines = {}

            if not sub_lines:
                raise ValidationError(f"sub-line missing for item at index: {index}")

            if line := existing_product_lines.pop(item_data.get("id"), None):
                to_update_lines.append(line)
                existing_sub_lines = line.sub_lines.filter(
                    parent__isnull=False
                ).in_bulk()
            else:
                line = InvoiceProductLineItem()
                to_create_lines.append(line)

            line.invoice = instance
            first_sub_line_product = sub_lines[0].get("product")
            line.product = (
                first_sub_line_product.parent or first_sub_line_product
            )  # ideally, the sub-lines are variants of the same product.

            _total_sub_line_price_amount = 0
            _total_sub_line_qty = 0
            _total_sub_line_cost_amount = 0

            for attr, value in item_data.items():
                setattr(line, attr, value)

            for sub_line_entry in sub_lines:
                sub_line_data = sub_line_entry.copy()
                existing_sub_line = existing_sub_lines.pop(
                    sub_line_data.get("id"), None
                )
                if existing_sub_line:
                    _sub_line = existing_sub_line
                    to_update_sub_lines.append(_sub_line)
                else:
                    _sub_line = InvoiceProductLineItem(parent=line, invoice=instance)
                    to_create_sub_lines.append(_sub_line)

                _sub_line.invoice = instance
                _sub_line.parent = line
                _sub_line.quantity = sub_line_data.pop("quantity", 1)
                if _sub_line.quantity < 0:
                    raise ValidationError(
                        f"sub-line quantity cannot be negative for item at index: {index}"
                    )

                _total_sub_line_qty += _sub_line.quantity
                _total_sub_line_price_amount += _sub_line.quantity * sub_line_data.get(
                    "unit_price", 0
                )
                _total_sub_line_cost_amount += _sub_line.quantity * sub_line_data.get(
                    "unit_cost", 0
                )

                for attr, value in sub_line_data.items():
                    setattr(_sub_line, attr, value)

            to_delete_sub_lines.extend(existing_sub_lines.keys())

            line.quantity = _total_sub_line_qty
            if _total_sub_line_qty:
                line.unit_price = _total_sub_line_price_amount / _total_sub_line_qty
                line.unit_cost = _total_sub_line_cost_amount / _total_sub_line_qty
            else:
                line.unit_price = 0
                line.unit_cost = 0

        to_delete_lines = list(existing_product_lines.keys())

        InvoiceProductLineItem.objects.bulk_create(to_create_lines)
        InvoiceProductLineItem.objects.bulk_update(
            to_update_lines,
            fields=[
                "invoice",
                "product",
                "description",
                "unit_cost",
                "unit_price",
                "quantity",
                "is_taxable",
            ],
        )

        InvoiceProductLineItem.objects.bulk_create(to_create_sub_lines)
        InvoiceProductLineItem.objects.bulk_update(
            to_update_sub_lines,
            fields=[
                "invoice",
                "product",
                "parent",
                "unit_cost",
                "unit_price",
                "quantity",
                "markup_type",
                "markup",
                "ref_co_item",
                "unit_cost_breakdown",
            ],
        )

        InvoiceProductLineItem.objects.filter(
            id__in=to_delete_lines + to_delete_sub_lines
        ).delete()

    def _update_vendor_service_lines(self, instance, vendor_service_lines: list):
        if vendor_service_lines is None:
            return

        to_create = []
        to_update = []

        existing_vendor_lines = instance.vendor_service_lines.in_bulk()

        for i in vendor_service_lines:
            item_data = i.copy()

            if line := existing_vendor_lines.pop(item_data.get("id"), None):
                to_update.append(line)
            else:
                line = InvoiceVendorServiceLine(invoice=instance)
                to_create.append(line)
            for attr, value in item_data.items():
                setattr(line, attr, value)

        InvoiceVendorServiceLine.objects.bulk_create(to_create, batch_size=1500)
        InvoiceVendorServiceLine.objects.bulk_update(
            to_update,
            fields=[
                "description",
                "rate",
                "quantity",
                "is_taxable",
                "vendor_service",
                "ref_po_vendor_service",
            ],
        )
        InvoiceVendorServiceLine.objects.filter(
            id__in=list(existing_vendor_lines.keys())
        ).delete()

    def _update_additional_fee_lines(self, instance, additional_fee_lines: list):

        if additional_fee_lines is None:
            return

        to_create = []
        to_update = []

        existing_fee_lines = instance.additional_fee_lines.in_bulk()

        for i in additional_fee_lines:
            item_data = i.copy()

            if line := existing_fee_lines.pop(item_data.get("id"), None):
                to_update.append(line)
            else:
                line = InvoiceAdditionalFeeLine(invoice=instance)
                to_create.append(line)
            for attr, value in item_data.items():
                setattr(line, attr, value)

        InvoiceAdditionalFeeLine.objects.bulk_create(to_create, batch_size=1500)
        InvoiceAdditionalFeeLine.objects.bulk_update(
            to_update,
            fields=[
                "description",
                "quantity",
                "unit_price",
                "is_taxable",
                "ref_project_additional_service",
            ],
        )
        InvoiceAdditionalFeeLine.objects.filter(
            id__in=list(existing_fee_lines.keys())
        ).delete()

    def _update_project_tracker_lines(self, instance, project_tracker_lines: list):
        if project_tracker_lines is None:
            return

        to_create = []
        to_update = []

        existing_fee_lines = instance.project_tracker_lines.in_bulk()

        for i in project_tracker_lines:
            item_data = i.copy()

            if line := existing_fee_lines.pop(item_data.get("id"), None):
                to_update.append(line)
            else:
                line = ProjectTimeTrackerLine(invoice=instance)
                to_create.append(line)
            for attr, value in item_data.items():
                setattr(line, attr, value)

        ProjectTimeTrackerLine.objects.bulk_create(to_create, batch_size=1500)
        ProjectTimeTrackerLine.objects.bulk_update(
            to_update,
            fields=["project", "elapsed_hour", "hourly_rate", "is_taxable"],
        )
        ProjectTimeTrackerLine.objects.filter(
            id__in=list(existing_fee_lines.keys())
        ).delete()

    def _update_task_lines(self, instance, task_lines: list):
        if task_lines is None:
            return
        to_create_task_lines = []
        to_update_task_lines = []

        existing_task_line_items = instance.task_lines.in_bulk(
            field_name="task"
        )  # field_name: task as task has to be unique, in other words- one task can have max one invoice line item (o2o relation)

        for i in task_lines:
            task = i.get("task")
            description = i.get("description")
            amount = i.get("amount")
            if task in existing_task_line_items:
                to_update = existing_task_line_items.pop(task, None)
                to_update.description = description
                to_update.amount = amount
                to_update_task_lines.append(to_update)
            else:
                to_create_task_lines.append(
                    InvoiceTaskLine(
                        invoice=instance,
                        task=task,
                        description=description,
                        amount=amount,
                    )
                )
            InvoiceTaskLine.objects.bulk_create(to_create_task_lines)
            InvoiceTaskLine.objects.bulk_update(
                to_update_task_lines,
                fields=[
                    "description",
                    "elapsed_hour",
                    "hourly_rate",
                ],
            )

            # deleting the rest of the lines from the existing lines
            InvoiceTaskLine.objects.filter(
                id__in=[i.id for i in existing_task_line_items.values()]
            ).delete()

    def _upsert_purchase_order_lines(self, instance, purchase_order_lines: list):
        if purchase_order_lines is None:
            return

        to_create = []
        to_update = []
        line_item_links: list[tuple[InvoicePOLine, list[int] | None]] = []

        existing_po_lines = instance.purchase_order_lines.in_bulk()

        for i in purchase_order_lines:
            item_data = i.copy()
            po_item_ids = item_data.pop("purchase_order_item_ids", None)

            if line := existing_po_lines.pop(item_data.get("id"), None):
                to_update.append(line)
            else:
                line = InvoicePOLine(invoice=instance)
                to_create.append(line)
            for attr, value in item_data.items():
                setattr(line, attr, value)
            line_item_links.append((line, po_item_ids))

        InvoicePOLine.objects.bulk_create(to_create, batch_size=1500)
        InvoicePOLine.objects.bulk_update(
            to_update,
            fields=[
                "purchase_order",
                "description",
                "quantity",
                "unit_price",
                "unit_cost",
                "is_taxable",
                "markup_type",
                "markup",
                "cost_tax",
            ],
        )
        valid_po_item_ids = {
            int(pid)
            for _, ids in line_item_links
            if ids is not None
            for pid in ids
            if pid is not None
        }
        existing_po_items = {
            item.id: item
            for item in POItem.objects.filter(id__in=valid_po_item_ids).only(
                "id", "order_id"
            )
        }

        link_rows = []
        InvoicePOLineItem = InvoicePOLine.purchase_order_items.through
        for line, po_item_ids in line_item_links:
            if po_item_ids is None:
                continue
            InvoicePOLineItem.objects.filter(invoice_po_line=line).delete()
            if not po_item_ids:
                continue

            for po_item_id in po_item_ids:
                po_item = existing_po_items.get(int(po_item_id))
                if not po_item:
                    raise ValidationError(
                        f"Purchase order item not found: {po_item_id}"
                    )
                if po_item.order_id != line.purchase_order_id:
                    raise ValidationError(
                        f"Purchase order item {po_item_id} does not belong to purchase order {line.purchase_order_id}"
                    )
                link_rows.append(
                    InvoicePOLineItem(
                        invoice_po_line=line,
                        purchase_order_item_id=po_item.id,
                    )
                )
        if link_rows:
            InvoicePOLine.purchase_order_items.through.objects.bulk_create(
                link_rows, ignore_conflicts=True, batch_size=1500
            )

        InvoicePOLine.objects.filter(id__in=list(existing_po_lines.keys())).delete()

    def _upsert_shipment_lines(self, instance, shipment_lines: list):
        if shipment_lines is None:
            return

        to_create = []
        to_update = []

        existing_shipment_lines = instance.shipment_lines.in_bulk()

        for i in shipment_lines:
            item_data = i.copy()

            if line := existing_shipment_lines.pop(item_data.get("id"), None):
                to_update.append(line)
            else:
                line = InvoiceShipmentLine(invoice=instance)
                to_create.append(line)
            for attr, value in item_data.items():
                setattr(line, attr, value)

        InvoiceShipmentLine.objects.bulk_create(to_create, batch_size=1500)
        InvoiceShipmentLine.objects.bulk_update(
            to_update,
            fields=[
                "shipment",
                "description",
                "amount",
                "is_taxable",
            ],
        )
        InvoiceShipmentLine.objects.filter(
            id__in=list(existing_shipment_lines.keys())
        ).delete()

    def create(self, validated_data):
        task_lines = validated_data.pop("task_lines", [])

        product_lines = validated_data.pop("product_lines", [])
        vendor_service_lines = validated_data.pop("vendor_service_lines", [])
        additional_fee_lines = validated_data.pop("additional_fee_lines", [])
        project_tracker_lines = validated_data.pop("project_tracker_lines", [])
        purchase_order_lines = validated_data.pop("purchase_order_lines", [])
        shipment_lines = validated_data.pop("shipment_lines", [])

        invoice = Invoice.objects.create(**validated_data)

        self._add_product_lines(invoice, product_lines)
        self._add_vendor_service_lines(invoice, vendor_service_lines)
        self._add_additional_fee_lines(invoice, additional_fee_lines)
        self._add_project_tracker_lines(invoice, project_tracker_lines)
        self._add_task_lines(invoice, task_lines)
        self._upsert_purchase_order_lines(invoice, purchase_order_lines)
        self._upsert_shipment_lines(invoice, shipment_lines)
        return invoice

    def update(self, instance, validated_data):
        product_lines = validated_data.pop("product_lines", None)

        task_lines = validated_data.pop("task_lines", None)
        vendor_service_lines = validated_data.pop("vendor_service_lines", None)
        additional_fee_lines = validated_data.pop("additional_fee_lines", None)
        project_tracker_lines = validated_data.pop("project_tracker_lines", None)
        purchase_order_lines = validated_data.pop("purchase_order_lines", None)
        shipment_lines = validated_data.pop("shipment_lines", None)

        for attr, value in validated_data.items():
            setattr(instance, attr, value)
        instance.save()

        self._update_product_lines(instance=instance, product_lines=product_lines)
        self._update_vendor_service_lines(instance, vendor_service_lines)
        self._update_additional_fee_lines(instance, additional_fee_lines)
        self._update_project_tracker_lines(instance, project_tracker_lines)
        self._update_task_lines(instance, task_lines)
        self._upsert_purchase_order_lines(instance, purchase_order_lines)
        self._upsert_shipment_lines(instance, shipment_lines)

        return instance


class InvoicePaymentSerializer(BaseModelSerializer):
    class Meta:
        model = InvoicePayment
        fields = "__all__"
        read_only_fields = ["qbo_id"]


class InvoiceAssetSerializer(BaseModelSerializer):
    representor_serializers = {"asset": AssetSerializer}

    class Meta:
        model = InvoiceAsset
        fields = "__all__"


class InvoiceStatusUpdateSerializer(BaseModelSerializer):
    class Meta:
        model = Invoice
        fields = ["status"]


class InvoiceListSerializer(BaseModelSerializer):
    code = serializers.CharField(read_only=True)
    amount_paid = serializers.ReadOnlyField()
    representor_serializers = {
        "project": ProjectMiniSerializer,
        "client": UserBasicInfoSerializer,
    }

    class Meta:
        model = Invoice
        fields = [
            "id",
            "code",
            "amount_paid",
            "status",
            "total_amount",
            "due_date",
            "client",
        ]
