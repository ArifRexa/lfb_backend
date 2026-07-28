from decimal import Decimal

import pandas as pd
from django.db import transaction
from django.db.models import Case, DecimalField, F, Sum, Value, When
from django.db.models.functions import Coalesce, Concat, Round
from rest_framework import serializers
from rest_framework.exceptions import ValidationError

from app.utils import as_money
from app.utils.serializers import BaseModelSerializer, ContentTypeByNameSerializer
from billing.models import (
    Bill,
    Invoice,
    InvoiceAdditionalFeeLine,
    InvoiceAsset,
    InvoiceCOLine,
    InvoicePayment,
    InvoicePOLine,
    InvoiceProductLineItem,
    InvoiceShipmentLine,
    InvoiceTaskLine,
    InvoiceVendorServiceLine,
    PayableBill,
    ProjectTimeTrackerLine,
)
from client.models import OrderItem
from client.serializers import OrderItemSerializer as COItemSerializers
from client.serializers import ShipmentMiniSerializer
from inventory.serializers import (
    MiniProductSerializerNoInventoryLocation,
    ProductOnlyMiniSerializer,
    ProductVariantOnlyMiniSerializer,
)
from library.serializers import AssetSerializer
from project.models import Project
from project.serializers.project import (
    OnlyProjectDetailsMiniSerializer,
    ProjectMiniSerializer,
)
from project.serializers.task import TaskMiniSerializer
from purchase_order.models import OrderItem as POItem
from purchase_order.serializers.order import (
    OrderItemSerializer as POItemSerializer,
)
from purchase_order.serializers.order import OrderMiniSerializer as POMiniSerializer
from purchase_order.serializers.order import (
    OrderVendorService as POServiceItem,
)
from purchase_order.serializers.order import (
    OrderVendorServiceSerializer as POServiceSerializer,
)
from purchase_order.serializers.vendor import (
    MiniVendorServiceSerializer,
    VendorMiniSerializer,
)
from user.models import User
from user.serializers import UserBasicInfoSerializer
from user.serializers.address import AddressSerializer


class ClientProfitabilityReportSerializer(serializers.ModelSerializer):
    client_name = serializers.CharField(source="name", read_only=True)
    client_type = serializers.CharField(source="revenue_type", read_only=True)
    revenue = serializers.DecimalField(
        max_digits=16, decimal_places=3, read_only=True
    )
    product_costs = serializers.DecimalField(
        max_digits=16, decimal_places=3, read_only=True
    )
    service_costs = serializers.DecimalField(
        max_digits=16, decimal_places=3, read_only=True
    )
    shipping_costs = serializers.DecimalField(
        max_digits=16, decimal_places=3, read_only=True
    )
    labor_costs = serializers.DecimalField(
        max_digits=16, decimal_places=3, read_only=True
    )
    gross_profit = serializers.DecimalField(
        max_digits=16, decimal_places=3, read_only=True
    )
    net_profit = serializers.DecimalField(
        max_digits=16, decimal_places=3, read_only=True
    )
    gross_margin_percent = serializers.DecimalField(
        max_digits=16, decimal_places=3, allow_null=True, read_only=True
    )
    net_margin_percent = serializers.DecimalField(
        max_digits=16, decimal_places=3, allow_null=True, read_only=True
    )

    class Meta:
        model = User
        fields = [
            "id",
            "client_name",
            "client_type",
            "revenue",
            "product_costs",
            "service_costs",
            "shipping_costs",
            "labor_costs",
            "gross_profit",
            "net_profit",
            "gross_margin_percent",
            "net_margin_percent",
        ]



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
        max_digits=16, decimal_places=3, read_only=True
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
                    output_field=DecimalField(max_digits=16, decimal_places=3),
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
    amount = serializers.DecimalField(max_digits=16, decimal_places=3, read_only=True)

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
    amount = serializers.DecimalField(max_digits=16, decimal_places=3, read_only=True)

    class Meta:
        model = InvoiceAdditionalFeeLine
        exclude = ["invoice"]


class ProjectTrackerLineSerializer(BaseModelSerializer):
    id = serializers.IntegerField(required=False)
    amount = serializers.DecimalField(max_digits=16, decimal_places=3, read_only=True)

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
    amount = serializers.DecimalField(max_digits=16, decimal_places=3, read_only=True)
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
    amount = serializers.DecimalField(max_digits=16, decimal_places=3, read_only=True)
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
    amount = serializers.DecimalField(max_digits=16, decimal_places=3, read_only=True)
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

    class Meta:
        model = InvoicePOLine
        exclude = ["invoice"]
        ignore_always_exclude_fields = ["is_active"]

    def to_representation(self, instance):
        data = super().to_representation(instance)
        data["items"] = POItemSerializer(instance.items.all(), many=True).data
        data["services"] = POServiceSerializer(instance.services.all(), many=True).data
        return data


class InvoiceCOLineSerializer(BaseModelSerializer):
    id = serializers.IntegerField(required=False)
    amount = serializers.DecimalField(max_digits=16, decimal_places=3, read_only=True)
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

    # representor_serializers = {"purchase_order": POMiniSerializer}

    class Meta:
        model = InvoiceCOLine
        exclude = ["invoice"]
        ignore_always_exclude_fields = ["is_active"]

    def to_representation(self, instance):
        data = super().to_representation(instance)
        data["items"] = COItemSerializers(instance.items.all(), many=True).data
        data["services"] = POServiceSerializer(instance.services.all(), many=True).data
        return data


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

    customer_order_lines = InvoiceCOLineSerializer(
        many=True, required=False, allow_null=True, allow_empty=True
    )

    tax_total = serializers.DecimalField(
        max_digits=16, decimal_places=3, read_only=True
    )
    discount_total = serializers.DecimalField(
        max_digits=16, decimal_places=3, read_only=True
    )
    total_amount = serializers.DecimalField(
        max_digits=16, decimal_places=3, read_only=True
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

        co_lines = data.get("customer_order_lines") or []
        if co_lines:
            data["customer_order_lines"] = sorted(
                co_lines, key=lambda x: x.get("order", 0)
            )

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

            line_data = line
            line_data.pop("purchase_order", None)
            grouped_by_po[po_id]["groups"].append(line_data)

        data["purchase_order_lines"] = list(grouped_by_po.values())
        return data

    def _upsert_product_lines(self, instance, product_lines: list | None):
        if product_lines is None:
            return
        if product_lines == []:
            instance.product_lines.all().delete()
            return

        to_create_lines: list[InvoiceProductLineItem] = []
        to_update_lines: list[InvoiceProductLineItem] = []
        to_create_sub_lines: list[InvoiceProductLineItem] = []
        to_update_sub_lines: list[InvoiceProductLineItem] = []

        existing_parent_lines = instance.product_lines.filter(
            parent__isnull=True
        ).in_bulk()
        existing_sub_lines = instance.product_lines.filter(
            parent__isnull=False
        ).in_bulk()

        for index, item in enumerate(product_lines):
            item_data = item.copy()
            sub_lines = item_data.pop("sub_lines", [])

            if not sub_lines:
                raise ValidationError(f"sub-line missing for item at index: {index}")

            line_id = item_data.get("id")
            if line_id is not None and (
                line := existing_parent_lines.pop(line_id, None)
            ):
                to_update_lines.append(line)
            else:
                line = InvoiceProductLineItem()
                to_create_lines.append(line)

            line.invoice = instance
            first_sub_line_product = sub_lines[0].get("product")
            line.product = first_sub_line_product.parent or first_sub_line_product

            total_qty = 0
            total_price_amount = 0
            total_cost_amount = 0

            for attr, value in item_data.items():
                setattr(line, attr, value)

            for sub_line_entry in sub_lines:
                sub_line_data = sub_line_entry.copy()

                sub_line_id = sub_line_data.get("id")
                if sub_line_id is not None and (
                    sub_line := existing_sub_lines.pop(sub_line_id, None)
                ):
                    to_update_sub_lines.append(sub_line)
                else:
                    sub_line = InvoiceProductLineItem(parent=line, invoice=instance)
                    to_create_sub_lines.append(sub_line)

                sub_line.invoice = instance
                sub_line.parent = line
                sub_line.quantity = sub_line_data.pop("quantity", 1)
                if sub_line.quantity < 0:
                    raise ValidationError(
                        f"sub-line quantity cannot be negative for item at index: {index}"
                    )

                total_qty += sub_line.quantity
                total_price_amount += sub_line.quantity * sub_line_data.get(
                    "unit_price", 0
                )
                total_cost_amount += sub_line.quantity * sub_line_data.get(
                    "unit_cost", 0
                )

                for attr, value in sub_line_data.items():
                    setattr(sub_line, attr, value)

            line.quantity = total_qty
            if total_qty:
                line.unit_price = total_price_amount / total_qty
                line.unit_cost = total_cost_amount / total_qty
            else:
                line.unit_price = 0
                line.unit_cost = 0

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

        to_delete_ids = list(existing_parent_lines.keys()) + list(
            existing_sub_lines.keys()
        )
        if to_delete_ids:
            InvoiceProductLineItem.objects.filter(id__in=to_delete_ids).delete()

    def _upsert_vendor_service_lines(self, instance, vendor_service_lines: list | None):
        if vendor_service_lines is None:
            return
        if vendor_service_lines == []:
            instance.vendor_service_lines.all().delete()
            return

        to_create: list[InvoiceVendorServiceLine] = []
        to_update: list[InvoiceVendorServiceLine] = []
        existing_vendor_lines = instance.vendor_service_lines.in_bulk()

        for i in vendor_service_lines:
            item_data = i.copy()
            line_id = item_data.get("id")
            if line_id is not None and (
                line := existing_vendor_lines.pop(line_id, None)
            ):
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
        if existing_vendor_lines:
            InvoiceVendorServiceLine.objects.filter(
                id__in=list(existing_vendor_lines.keys())
            ).delete()

    def _upsert_additional_fee_lines(self, instance, additional_fee_lines: list | None):
        if additional_fee_lines is None:
            return
        if additional_fee_lines == []:
            instance.additional_fee_lines.all().delete()
            return

        to_create: list[InvoiceAdditionalFeeLine] = []
        to_update: list[InvoiceAdditionalFeeLine] = []
        existing_fee_lines = instance.additional_fee_lines.in_bulk()

        for i in additional_fee_lines:
            item_data = i.copy()
            line_id = item_data.get("id")
            if line_id is not None and (line := existing_fee_lines.pop(line_id, None)):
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
        if existing_fee_lines:
            InvoiceAdditionalFeeLine.objects.filter(
                id__in=list(existing_fee_lines.keys())
            ).delete()

    def _upsert_project_tracker_lines(
        self, instance, project_tracker_lines: list | None
    ):
        if project_tracker_lines is None:
            return
        if project_tracker_lines == []:
            instance.project_tracker_lines.all().delete()
            return

        to_create: list[ProjectTimeTrackerLine] = []
        to_update: list[ProjectTimeTrackerLine] = []
        existing_tracker_lines = instance.project_tracker_lines.in_bulk()

        for i in project_tracker_lines:
            item_data = i.copy()
            line_id = item_data.get("id")
            if line_id is not None and (
                line := existing_tracker_lines.pop(line_id, None)
            ):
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
        if existing_tracker_lines:
            ProjectTimeTrackerLine.objects.filter(
                id__in=list(existing_tracker_lines.keys())
            ).delete()

    def _upsert_task_lines(self, instance, task_lines: list | None):
        if task_lines is None:
            return
        if not task_lines:
            instance.task_lines.all().delete()
            return

        to_create: list[InvoiceTaskLine] = []
        to_update: list[InvoiceTaskLine] = []

        existing_task_lines = instance.task_lines.in_bulk()
        existing_by_task_id = {
            line.task_id: line
            for line in existing_task_lines.values()
            if line.task_id is not None
        }

        for i in task_lines:
            item_data = i.copy()
            line = None

            line_id = item_data.get("id")
            if line_id is not None:
                line = existing_task_lines.pop(line_id, None)
                if line and line.task_id is not None:
                    existing_by_task_id.pop(line.task_id, None)

            if line is None:
                task = item_data.get("task")
                task_id = getattr(task, "pk", task)
                if task_id is not None:
                    line = existing_by_task_id.pop(task_id, None)
                    if line is not None:
                        existing_task_lines.pop(line.id, None)

            if line is not None:
                to_update.append(line)
            else:
                line = InvoiceTaskLine(invoice=instance)
                to_create.append(line)

            line.invoice = instance
            for attr, value in item_data.items():
                setattr(line, attr, value)

        InvoiceTaskLine.objects.bulk_create(to_create, batch_size=1500)
        InvoiceTaskLine.objects.bulk_update(
            to_update,
            fields=[
                "name",
                "task",
                "description",
                "elapsed_hour",
                "hourly_rate",
                "is_taxable",
            ],
        )
        if existing_task_lines:
            InvoiceTaskLine.objects.filter(
                id__in=list(existing_task_lines.keys())
            ).delete()

    def _upsert_purchase_order_lines(self, instance, purchase_order_lines: list):
        if purchase_order_lines is None:
            return
        if purchase_order_lines == []:
            instance.purchase_order_lines.all().delete()
            return

        to_create = []
        to_update = []
        line_item_links: list[tuple[InvoicePOLine, list[int] | None]] = []
        line_service_links: list[tuple[InvoicePOLine, list[int] | None]] = []

        existing_po_lines = instance.purchase_order_lines.in_bulk()

        for i in purchase_order_lines:
            item_data = i.copy()
            po_item_ids = item_data.pop("items", None)
            po_service_ids = item_data.pop("services", None)

            if line := existing_po_lines.pop(item_data.get("id"), None):
                to_update.append(line)
            else:
                line = InvoicePOLine(invoice=instance)
                to_create.append(line)
            for attr, value in item_data.items():
                setattr(line, attr, value)
            line_item_links.append((line, po_item_ids))
            line_service_links.append((line, po_service_ids))

        InvoicePOLine.objects.bulk_create(to_create, batch_size=1500)
        InvoicePOLine.objects.bulk_update(
            to_update,
            fields=[
                "name",
                "purchase_order",
                "description",
                "quantity",
                "unit_price",
                "unit_cost",
                "is_taxable",
                "markup_type",
                "markup",
                "cost_tax",
                "is_active",
                "is_group",
            ],
        )
        for item in line_item_links:
            item[0].items.clear()
            item[0].items.add(*item[1])
        for service in line_service_links:
            service[0].services.clear()
            service[0].services.add(*service[1])

        InvoicePOLine.objects.filter(id__in=list(existing_po_lines.keys())).delete()

    def _upsert_shipment_lines(self, instance, shipment_lines: list):
        if shipment_lines is None:
            return
        if shipment_lines == []:
            instance.shipment_lines.all().delete()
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

    def _upsert_customer_order_lines(self, instance, customer_order_lines: list):
        if customer_order_lines is None:
            return
        if customer_order_lines == []:
            instance.customer_order_lines.all().delete()
            return

        to_create = []
        to_update = []
        line_item_links: list[tuple[InvoiceCOLine, list[int] | None]] = []
        line_service_links: list[tuple[InvoiceCOLine, list[int] | None]] = []

        existing_co_lines = instance.customer_order_lines.in_bulk()

        for i in customer_order_lines:
            item_data = i.copy()
            co_item_ids = item_data.pop("items", None)
            co_service_ids = item_data.pop("services", None)

            if line := existing_co_lines.pop(item_data.get("id"), None):
                to_update.append(line)
            else:
                line = InvoiceCOLine(invoice=instance)
                to_create.append(line)
            for attr, value in item_data.items():
                setattr(line, attr, value)
            line_item_links.append((line, co_item_ids))
            line_service_links.append((line, co_service_ids))

        InvoiceCOLine.objects.bulk_create(to_create, batch_size=1500)
        InvoiceCOLine.objects.bulk_update(
            to_update,
            fields=[
                "name",
                "customer_order",
                "description",
                "quantity",
                "unit_price",
                "unit_cost",
                "is_taxable",
                "markup_type",
                "markup",
                "cost_tax",
                "is_active",
                "is_group",
                "order",
            ],
        )
        for item in line_item_links:
            item[0].items.clear()
            item[0].items.add(*item[1])
        for service in line_service_links:
            service[0].services.clear()
            service[0].services.add(*service[1])

        InvoiceCOLine.objects.filter(id__in=list(existing_co_lines.keys())).delete()

    @transaction.atomic()
    def create(self, validated_data):
        task_lines = validated_data.pop("task_lines", None)

        product_lines = validated_data.pop("product_lines", None)
        vendor_service_lines = validated_data.pop("vendor_service_lines", None)
        additional_fee_lines = validated_data.pop("additional_fee_lines", None)
        project_tracker_lines = validated_data.pop("project_tracker_lines", None)
        purchase_order_lines = validated_data.pop("purchase_order_lines", None)
        shipment_lines = validated_data.pop("shipment_lines", None)
        customer_order_lines = validated_data.pop("customer_order_lines", None)

        invoice = Invoice.objects.create(**validated_data)

        self._upsert_product_lines(invoice, product_lines)
        self._upsert_vendor_service_lines(invoice, vendor_service_lines)
        self._upsert_additional_fee_lines(invoice, additional_fee_lines)
        self._upsert_project_tracker_lines(invoice, project_tracker_lines)
        self._upsert_task_lines(invoice, task_lines)
        self._upsert_purchase_order_lines(invoice, purchase_order_lines)
        self._upsert_shipment_lines(invoice, shipment_lines)
        self._upsert_customer_order_lines(invoice, customer_order_lines)
        return invoice

    @transaction.atomic()
    def update(self, instance, validated_data):
        product_lines = validated_data.pop("product_lines", None)

        task_lines = validated_data.pop("task_lines", None)
        vendor_service_lines = validated_data.pop("vendor_service_lines", None)
        additional_fee_lines = validated_data.pop("additional_fee_lines", None)
        project_tracker_lines = validated_data.pop("project_tracker_lines", None)
        purchase_order_lines = validated_data.pop("purchase_order_lines", None)
        shipment_lines = validated_data.pop("shipment_lines", None)
        customer_order_lines = validated_data.pop("customer_order_lines", None)

        for attr, value in validated_data.items():
            setattr(instance, attr, value)
        instance.save()

        self._upsert_product_lines(instance, product_lines)
        self._upsert_vendor_service_lines(instance, vendor_service_lines)
        self._upsert_additional_fee_lines(instance, additional_fee_lines)
        self._upsert_project_tracker_lines(instance, project_tracker_lines)
        self._upsert_task_lines(instance, task_lines)
        self._upsert_purchase_order_lines(instance, purchase_order_lines)
        self._upsert_shipment_lines(instance, shipment_lines)
        self._upsert_customer_order_lines(instance, customer_order_lines)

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


class InvoiceUpdateStatusSerializer(BaseModelSerializer):
    class Meta:
        model = Invoice
        fields = ["status"]


class InvoiceListSerializer(BaseModelSerializer):
    code = serializers.CharField(read_only=True)
    amount_paid = serializers.ReadOnlyField()
    representor_serializers = {
        "project": OnlyProjectDetailsMiniSerializer,
        "client": UserBasicInfoSerializer,
    }

    class Meta:
        model = Invoice
        fields = [
            "id",
            "name",
            "code",
            "amount_paid",
            "status",
            "total_amount",
            "due_date",
            "client",
            "bill_date",
            "project",
            "client",
            "created_at",
            "updated_at",
        ]


### CO Audit Serializer


class POItemServiceLinkSerializer(BaseModelSerializer):
    po_code = serializers.CharField(source="order.code", read_only=True)
    representor_serializers = {"vendor_service": MiniVendorServiceSerializer}

    class Meta:
        model = POServiceItem
        fields = "__all__"

    def to_representation(self, instance):
        data = super().to_representation(instance)
        total_lines_in_order = instance.order.vendor_services.aggregate(
            total_qty=Sum("quantity")
        ).get("total_qty")

        po_shipping_cost_amount = instance.order.shipping_cost
        po_tax_amount = instance.order.tax_amount

        unit_shipping_cost_amount = Decimal(
            po_shipping_cost_amount / total_lines_in_order
        ) or Decimal(0)
        unit_tax_amount = Decimal(po_tax_amount / total_lines_in_order) or Decimal(0)
        calculated_cost_price = as_money(instance.rate + unit_shipping_cost_amount)

        data["cost_tax_amount"] = po_tax_amount
        data["shipping_cost_amount"] = po_shipping_cost_amount
        data["calculated_cost_rate"] = calculated_cost_price
        data["calculated_cost_amount"] = calculated_cost_price * instance.quantity
        data["unit_tax_amount"] = unit_tax_amount
        data["unit_shipping_cost"] = unit_shipping_cost_amount
        return data


class COItemPOItemLink(BaseModelSerializer):
    linked_services = POItemServiceLinkSerializer(many=True)

    class Meta:
        model = POItem
        fields = "__all__"


class AuditCOItemSerializer(BaseModelSerializer):
    representor_serializers = {"product": MiniProductSerializerNoInventoryLocation}

    class Meta:
        model = OrderItem
        fields = [
            "id",
            "product",
            "color",
            "quantity",
            "unit_cost",
            "unit_price",
        ]

    def to_representation(self, instance):
        data = super().to_representation(instance)
        calculated_unit_cost = Decimal(0)
        purchase_order_items = []
        cost_tax = Decimal(0)
        for po_link in instance.purchase_order_items.all():
            po = po_link.order
            base_unit_cost = po_link.unit_cost or Decimal("0")
            shipping_cost = po.shipping_cost or Decimal("0")
            tax_amount = po.tax_amount or Decimal("0")

            total_po_qty = sum(x.quantity or 0 for x in po.items.all())
            unit_shipping_cost = (
                as_money(Decimal(shipping_cost / total_po_qty))
                if total_po_qty
                else Decimal("0.00")
            )
            unit_tax_amount = (
                as_money(tax_amount / total_po_qty) if total_po_qty else Decimal("0.00")
            )
            extra_per_unit = unit_shipping_cost

            calculated_po_item_unit_cost = as_money(base_unit_cost + extra_per_unit)

            cost_tax += unit_tax_amount

            purchase_order_items.append(
                {
                    "id": po_link.id,
                    "order_id": po.id,
                    "order_code": po.code,
                    "unit_cost": base_unit_cost,
                    "shipping_cost": shipping_cost,
                    "tax_amount": tax_amount,
                    "unit_shipping_cost": unit_shipping_cost,
                    "unit_tax_amount": unit_tax_amount,
                    "calculated_unit_cost": as_money(calculated_po_item_unit_cost),
                    "type": "po_item",
                }
            )
            calculated_unit_cost += calculated_po_item_unit_cost

        for service in instance.linked_services.all():
            service_rate = service.rate or Decimal("0")
            service_shipping_cost = service.order.shipping_cost or Decimal("0")
            service_tax_amount = service.order.tax_amount or Decimal("0")
            service_quantity = service.quantity or 0
            unit_shipping_cost = (
                as_money(service_shipping_cost / service_quantity)
                if service_quantity
                else Decimal("0.00")
            )
            unit_tax_amount = (
                as_money(service_tax_amount / service_quantity)
                if service_quantity
                else Decimal("0.00")
            )
            calculated_service_unit_cost = as_money(service_rate + unit_shipping_cost)

            purchase_order_items.append(
                {
                    "id": service.id,
                    "order_id": service.order.id,
                    "order_code": service.order.code,
                    "unit_cost": service_rate,
                    "shipping_cost": service_shipping_cost,
                    "tax_amount": service_tax_amount,
                    "unit_shipping_cost": unit_shipping_cost,
                    "unit_tax_amount": unit_tax_amount,
                    "calculated_unit_cost": calculated_service_unit_cost,
                    "type": "linked_service",
                }
            )
            calculated_unit_cost += calculated_service_unit_cost
            cost_tax += unit_tax_amount

        data["calculated_unit_cost"] = as_money(calculated_unit_cost)
        data["purchase_order_items"] = purchase_order_items
        data["cost_tax"] = as_money(cost_tax)
        return data


class InvoiceTaskLineMiniSerializer(BaseModelSerializer):
    """
    Mini serializer for InvoiceTaskLine to be used in TaskSerializer and other serializers that need to display the invoice task line
    """

    invoice_code = serializers.CharField(source="invoice.code", read_only=True)

    class Meta:
        model = InvoiceTaskLine
        fields = ["id", "amount", "invoice", "invoice_code"]
