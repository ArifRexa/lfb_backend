from typing import Any, Iterable

import django.db.transaction
from django.db.models import F
from rest_framework import serializers

from app.utils.serializers import BaseModelSerializer
from client.serializers import (
    OrderItemSerializer as ClientOrderItemSerializer,
)
from inventory.models import Location, Product
from inventory.serializers import MiniProductSerializer
from inventory.services.locations import add_on_hand
from inventory.services.reservation import sync_incoming_for_po_items
from project.serializers.project import ProjectMiniSerializer
from purchase_order.constants import OrderStatusChoices
from purchase_order.models import Order, OrderItem, OrderVendorService
from purchase_order.serializers.vendor import (
    MiniVendorServiceSerializer,
    VendorMiniSerializer,
    VendorSerializer,
)
from user.models import User
from user.serializers import MiniUserSerializer
from user.serializers.address import AddressSerializer

# Matches Prefetch(..., to_attr=...) on OrderViewSet for line-level vendor services.
LINE_VENDOR_SERVICES_PREFETCH_TO_ATTR = "_prefetched_line_vendor_services"


class PurchaseOrderPDFUploadSerializer(serializers.Serializer):
    vendors_order_items = serializers.FileField(
        help_text="Vendor order PDF (up to 20 MB). Any filename is accepted."
    )

    def validate_vendors_order_items(self, value):
        if value.size > 20 * 1024 * 1024:
            raise serializers.ValidationError("The PDF must be 20 MB or smaller.")
        value.seek(0)
        header = value.read(5)
        value.seek(0)
        if header != b"%PDF-":
            raise serializers.ValidationError("Upload a PDF file.")
        return value


class ExtractedPurchaseOrderItemSerializer(serializers.Serializer):
    sku = serializers.CharField(allow_null=True)
    product_name = serializers.CharField(allow_null=True)
    color = serializers.CharField(allow_null=True)
    variant_name = serializers.CharField(allow_null=True)
    qty = serializers.IntegerField(allow_null=True)
    unit_price = serializers.FloatField(allow_null=True)
    total = serializers.FloatField(allow_null=True)
    matched_product = MiniProductSerializer(allow_null=True, read_only=True)


class ExtractedPartyAddressSerializer(serializers.Serializer):
    name = serializers.CharField(allow_null=True)
    attn = serializers.CharField(allow_null=True)
    address_line1 = serializers.CharField(allow_null=True)
    address_line2 = serializers.CharField(allow_null=True)
    city = serializers.CharField(allow_null=True)
    state = serializers.CharField(allow_null=True)
    postal_code = serializers.CharField(allow_null=True)


class PurchaseOrderPDFExtractionSerializer(serializers.Serializer):
    vendor = VendorMiniSerializer(allow_null=True, read_only=True)
    po = serializers.CharField(allow_null=True)
    bill_to_address = ExtractedPartyAddressSerializer()
    ship_to_address = ExtractedPartyAddressSerializer()
    items = ExtractedPurchaseOrderItemSerializer(many=True)


class ListOrderSerializer(BaseModelSerializer):
    project = ProjectMiniSerializer(read_only=True, source="task.project")

    @property
    def representor_serializers(self):
        from project.serializers import TaskMiniSerializer

        return {
            "task": TaskMiniSerializer,
            "vendor": VendorMiniSerializer,
        }

    class Meta:
        model = Order
        fields = [
            "id",
            "code",
            "status",
            "order_date",
            "due_date",
            "created_at",
            "updated_at",
            "task",
            "vendor",
            "vendor_override_reason",
            "vendor_override_notes",
            "project",
        ]


class OrderVendorServiceSerializer(BaseModelSerializer):
    id = serializers.IntegerField(required=False)

    representor_serializers = {
        "vendor_service": MiniVendorServiceSerializer,
        "project": ProjectMiniSerializer,
    }

    class Meta:
        model = OrderVendorService
        fields = "__all__"
        extra_kwargs = {
            "order": {"required": False},
            "ordering": {"required": False},
        }
        ref_name = "purchase_order_vendor_service"


class OrderItemSerializer(BaseModelSerializer):
    id = serializers.IntegerField(required=False)
    amount = serializers.DecimalField(
        max_digits=10, decimal_places=3, read_only=True, normalize_output=True
    )
    project = ProjectMiniSerializer(
        source="client_order_item.order.project", read_only=True
    )
    linked_services = serializers.SerializerMethodField()

    def get_linked_services(self, obj):
        order = obj.order
        prefetched = getattr(order, LINE_VENDOR_SERVICES_PREFETCH_TO_ATTR, None)
        if prefetched is not None:
            services = [
                s
                for s in prefetched
                if s.client_order_item_id == obj.client_order_item_id
            ]
            services.sort(key=lambda s: (s.ordering, s.id))
            return OrderVendorServiceSerializer(services, many=True).data
        if obj.client_order_item:
            qs = obj.client_order_item.linked_services.filter(
                order_id=obj.order_id
            ).order_by("ordering", "id")
        else:
            qs = OrderVendorService.objects.none()
        return OrderVendorServiceSerializer(qs, many=True).data

    @property
    def representor_serializers(self):
        from inventory.serializers import MiniProductSerializer

        return {
            "product": MiniProductSerializer,
            "client_order_item": ClientOrderItemSerializer,
            "client": MiniUserSerializer,
        }

    class Meta:
        model = OrderItem
        fields = "__all__"
        extra_kwargs = {
            "order": {"required": False},
        }
        validators = []
        ref_name = "purchase_order_item"


class OrderSerializer(BaseModelSerializer):
    items = OrderItemSerializer(many=True, required=False)
    vendor_services = OrderVendorServiceSerializer(many=True)

    representor_serializers = {
        "vendor": VendorSerializer,
        "ship_to_address": AddressSerializer,
        "billing_address": AddressSerializer,
    }

    readonly_fields = [
        "pending_at",
        "placed_at",
        "accepted_at",
        "in_transit_at",
        "out_for_delivery_at",
        "delivered_at",
        "returned_at",
        "canceled_at",
    ]

    class Meta:
        model = Order
        fields = "__all__"
        ref_name = "purchase_order"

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
            fields=["product", "color", "quantity", "unit_cost", "client_order_item"],
        )
        OrderItem.objects.filter(id__in=existing_items.keys()).delete()
        # bulk paths bypass signals: keep location-level incoming rows aligned.
        sync_incoming_for_po_items(
            list(instance.items.select_related("order", "order__sale_order"))
        )

    def _upsert_vendor_services(
        self, instance: Order, vendor_services_data: list[dict[str, Any]]
    ) -> None:
        if not vendor_services_data:
            return
        if vendor_services_data == []:
            instance.vendor_services.all().delete()
            return

        existing_services = instance.vendor_services.in_bulk()
        to_update_services = []
        to_create_services = []

        for service in vendor_services_data:
            if existing_service := existing_services.pop(service.get("id"), None):
                for key, value in service.items():
                    if key == "id":
                        continue
                    setattr(existing_service, key, value)
                to_update_services.append(existing_service)
            else:
                to_create_services.append(
                    OrderVendorService(**service | {"order": instance})
                )
        OrderVendorService.objects.bulk_create(to_create_services)
        OrderVendorService.objects.bulk_update(
            to_update_services,
            fields=[
                "vendor_service",
                "description",
                "rate",
                "quantity",
                "amount",
                "customer_order",
                "client_order_item",
            ],
        )
        OrderVendorService.objects.filter(id__in=existing_services.keys()).delete()

    @django.db.transaction.atomic
    def create(self, validated_data: dict[str, Any]) -> Any:
        items_data = validated_data.pop("items", [])
        vendor_services_data = validated_data.pop("vendor_services", [])

        purchase_order = Order.objects.create(**validated_data)
        self._upsert_items(purchase_order, items_data)
        self._upsert_vendor_services(purchase_order, vendor_services_data)
        return purchase_order

    @django.db.transaction.atomic
    def update(self, instance: Order, validated_data: dict[str, Any]) -> Any:
        vendor_services_data = validated_data.pop("vendor_services", None)
        items_data = validated_data.pop("items", None)
        for attr, value in validated_data.items():
            setattr(instance, attr, value)
        instance.save()
        self._upsert_vendor_services(instance, vendor_services_data)
        self._upsert_items(instance, items_data)

        return instance


class LocationReceiptSerializer(serializers.Serializer):
    product = serializers.PrimaryKeyRelatedField(queryset=Product.objects.all())
    location = serializers.PrimaryKeyRelatedField(queryset=Location.objects.all())
    quantity = serializers.IntegerField()


class OrderReceiveShipmentSerializer(serializers.Serializer):
    staff = serializers.PrimaryKeyRelatedField(queryset=User.objects.all())
    purchase_order = serializers.PrimaryKeyRelatedField(queryset=Order.objects.all())
    receipts = LocationReceiptSerializer(many=True)

    @django.db.transaction.atomic
    def create(self, validated_data: Any) -> Any:
        receipts = validated_data.pop("receipts", [])
        purchase_order = validated_data.get("purchase_order")
        product_deltas: dict[int, int] = {}

        for receipt in receipts:
            product = receipt["product"]
            qty = int(receipt.get("quantity") or 0)
            if qty <= 0:
                continue
            product_deltas[product.id] = product_deltas.get(product.id, 0) + qty
            add_on_hand(product, receipt["location"], qty)

        if purchase_order and product_deltas:
            to_update_items: list[OrderItem] = []
            for order_item in OrderItem.objects.filter(
                order=purchase_order, product_id__in=product_deltas.keys()
            ):
                delta = product_deltas.get(order_item.product_id, 0)
                if not delta:
                    continue
                order_item.received_quantity = order_item.received_quantity + delta
                to_update_items.append(order_item)
            if to_update_items:
                OrderItem.objects.bulk_update(
                    to_update_items, fields=["received_quantity", "updated_at"]
                )
                sync_incoming_for_po_items(to_update_items)
        if purchase_order:
            is_fully_received = not OrderItem.objects.filter(
                order=purchase_order, received_quantity__lt=F("quantity")
            ).exists()
            if is_fully_received:
                purchase_order.status = OrderStatusChoices.PROCESSED
                purchase_order.save(update_fields=["status"])
        return validated_data


class OrderMiniSerializer(BaseModelSerializer):
    representor_serializers = {
        "vendor": VendorMiniSerializer,
    }

    class Meta:
        model = Order
        fields = ["id", "name", "code", "vendor", "status"]


class DraftPOItemSerializer(OrderItemSerializer):
    amount = serializers.SerializerMethodField()

    @property
    def representor_serializers(self):
        from inventory.serializers import MiniProductSerializer

        return {
            "product": MiniProductSerializer,
            "client_order_item": ClientOrderItemSerializer,
            "client": MiniUserSerializer,
        }

    def get_linked_services(self, obj):
        return []

    def get_amount(self, obj):
        if obj.unit_cost is None:
            return None
        return obj.unit_cost * obj.quantity


class DraftPOSerializer(OrderSerializer):
    items = serializers.SerializerMethodField()
    vendor_services = serializers.SerializerMethodField()

    representor_serializers = {
        "vendor": VendorSerializer,
        "ship_to_address": AddressSerializer,
        "billing_address": AddressSerializer,
    }

    def get_items(self, obj):
        return DraftPOItemSerializer(getattr(obj, "_items", []), many=True).data

    def get_vendor_services(self, obj):
        return []
