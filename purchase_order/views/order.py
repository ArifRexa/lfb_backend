from django.conf import settings
from django.db.models import (
    Case,
    CharField,
    Count,
    DecimalField,
    F,
    OuterRef,
    Prefetch,
    Subquery,
    Sum,
    Value,
    When,
)
from django.db.models.functions import Cast, Coalesce, Concat
from django.utils import timezone
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, OpenApiResponse, extend_schema
from rest_framework import decorators, response, status
from rest_framework.parsers import FormParser, MultiPartParser

from app.utils.views import BaseModelViewSet, ExportMixin
from purchase_order.filters import OrderFilterSet, OrderVendorServiceFilterSet
from purchase_order.integrations.ssactivewear import SSActiveWearIntegration
from purchase_order.models import Order, OrderItem, OrderVendorService, Vendor
from purchase_order.serializers import OrderSerializer
from purchase_order.serializers.order import (
    LINE_VENDOR_SERVICES_PREFETCH_TO_ATTR,
    ListOrderSerializer,
    OrderReceiveShipmentSerializer,
    OrderVendorServiceSerializer,
    PurchaseOrderPDFExtractionSerializer,
    PurchaseOrderPDFUploadSerializer,
)
from purchase_order.services.invoice_matching import InvoiceMatchingService


class OrderViewSet(BaseModelViewSet, ExportMixin):
    queryset = (
        Order.objects.with_items()
        .select_related(
            "vendor",
        )
        .prefetch_related(
            Prefetch(
                "vendor_services",
                queryset=OrderVendorService.objects.filter(
                    client_order_item__isnull=True
                ).select_related(
                    "vendor_service",
                    "vendor_service__vendor",
                    "project",
                    "project__client",
                ),
            ),
            Prefetch(
                "vendor_services",
                queryset=OrderVendorService.objects.filter(
                    client_order_item__isnull=False
                ).select_related(
                    "vendor_service",
                    "vendor_service__vendor",
                    "project",
                    "project__client",
                ),
                to_attr=LINE_VENDOR_SERVICES_PREFETCH_TO_ATTR,
            ),
        )
        .all()
    )
    serializer_class = OrderSerializer
    filterset_class = OrderFilterSet
    action_serializers = {
        "list": ListOrderSerializer,
        "receive_shipment": OrderReceiveShipmentSerializer,
        "create_purchase_order_from_pdf": PurchaseOrderPDFUploadSerializer,
    }
    action_querysets = {
        "list": Order.objects.select_related("vendor", "task", "task__project").all()
    }
    search_fields = ["code", "vendor__name"]
    ordering_fields = [
        "id",
        "code",
        "status",
        "task",
        "vendor",
        "project",
        "order_date",
        "due_date",
        "created_at",
        "updated_at",
    ]
    ordering_field_map = {
        "vendor": "vendor__name",
        "task": "task__name",
        "project": "task__project__name",
    }

    @extend_schema(
        summary="Extract purchase order items from a vendor PDF",
        description=(
            "Upload a vendor PDF using vendors_order_items. Extracts the "
            "PO as a string, bill-to address, ship-to address, and product "
            "rows. Includes vendor when the extracted "
            "name matches a Vendor in the database. Each row includes "
            "matched_product when its SKU exists in inventory."
        ),
        request={"multipart/form-data": PurchaseOrderPDFUploadSerializer},
        responses={200: PurchaseOrderPDFExtractionSerializer},
    )
    @decorators.action(
        detail=False,
        methods=["post"],
        url_path="create-purchase-order-from-pdf",
        parser_classes=[MultiPartParser, FormParser],
    )
    def create_purchase_order_from_pdf(self, request, *args, **kwargs):
        from ai_agents.tools.vendor_order_tools import (
            ExtractVendorOrderPDFTool,
            VendorOrderExtractionError,
        )
        from inventory.models import Product
        from inventory.serializers import MiniProductSerializer
        from purchase_order.serializers.vendor import VendorMiniSerializer

        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        if not getattr(settings, "OPENAI_API_KEY", None):
            return response.Response(
                {
                    "detail": (
                        "PDF extraction is unavailable: OPENAI_API_KEY is not configured."
                    )
                },
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        uploaded_file = serializer.validated_data["vendors_order_items"]
        try:
            extraction = ExtractVendorOrderPDFTool().invoke(
                {"pdf_content": uploaded_file.read()}
            )
        except VendorOrderExtractionError as exc:
            return response.Response(
                {"detail": str(exc)}, status=status.HTTP_502_BAD_GATEWAY
            )

        items = extraction.get("items") or []
        skus = [item["sku"] for item in items if item.get("sku")]
        products_by_sku = {
            product.sku: product
            for product in Product.objects.filter(sku__in=skus)
        }
        for item in items:
            product = products_by_sku.get(item.get("sku"))
            item["matched_product"] = (
                MiniProductSerializer(product, context={"request": request}).data
                if product
                else None
            )

        vendor_name = (extraction.pop("vendor_name", None) or "").strip()
        vendor = (
            Vendor.objects.filter(name__icontains=vendor_name).first()
            if vendor_name
            else None
        )
        extraction["vendor"] = (
            VendorMiniSerializer(vendor, context={"request": request}).data
            if vendor
            else None
        )

        return response.Response(extraction)

    @decorators.action(detail=False, methods=["get"], url_path="export/xlsx")
    def export_xlsx(self, request):
        items_count_sq = (
            OrderItem.objects.filter(order_id=OuterRef("pk"))
            .values("order_id")
            .annotate(c=Count("id"))
            .values("c")[:1]
        )
        items_total_sq = (
            OrderItem.objects.filter(order_id=OuterRef("pk"))
            .values("order_id")
            .annotate(
                t=Coalesce(
                    Sum("amount"),
                    Value(
                        0, output_field=DecimalField(max_digits=20, decimal_places=3)
                    ),
                )
            )
            .values("t")[:1]
        )
        vendor_services_total_sq = (
            OrderVendorService.objects.filter(order_id=OuterRef("pk"))
            .values("order_id")
            .annotate(
                t=Coalesce(
                    Sum("amount"),
                    Value(
                        0, output_field=DecimalField(max_digits=20, decimal_places=3)
                    ),
                )
            )
            .values("t")[:1]
        )
        queryset = (
            self.filter_queryset(self.get_queryset())
            .annotate(
                items_count=Coalesce(Subquery(items_count_sq), Value(0)),
                raw_items_total=Coalesce(
                    Subquery(items_total_sq),
                    Value(
                        0, output_field=DecimalField(max_digits=20, decimal_places=3)
                    ),
                ),
                vendor_services_total=Coalesce(
                    Subquery(vendor_services_total_sq),
                    Value(
                        0, output_field=DecimalField(max_digits=20, decimal_places=3)
                    ),
                ),
            )
            .annotate(
                items_total=Case(
                    When(
                        vendor__vendor_type="service",
                        then=Value(
                            0,
                            output_field=DecimalField(max_digits=20, decimal_places=3),
                        ),
                    ),
                    default=F("raw_items_total"),
                    output_field=DecimalField(max_digits=20, decimal_places=3),
                ),
            )
            .annotate(
                grand_total=F("items_total") + F("vendor_services_total"),
            )
            # .annotate(
            #     name=Concat(
            #         Cast(F("vendor__code"), output_field=CharField()),
            #         Value(".USR-", output_field=CharField()),
            #         Cast(F("sale_order__client__id"), output_field=CharField()),
            #         output_field=CharField(),
            #     )
            # )
        )

        return ExportMixin.export_xlsx(
            self,
            request=request,
            queryset=queryset,
            columns=[
                "id",
                "vendor__name",
                "status",
                "order_date",
                "due_date",
                "items_count",
                "grand_total",
                "name",
            ],
            rename_columns={
                "id": "ID",
                "vendor__name": "Vendor",
                "status": "Status",
                "order_date": "Order Date",
                "due_date": "Due Date",
                "items_count": "Items Count",
                "grand_total": "Total",
                "name": "Name",
            },
            ordered_column=["id", "vendor__name"],
            filename=f"Purchase Orders-{timezone.now()}",
        )

    @decorators.action(methods=["post"], detail=False, url_path="receive-shipment")
    def receive_shipment(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return response.Response({"message": "Shipment Processed!"})

    @decorators.action(methods=["get"], detail=False, url_path="generate-code")
    def generate_code(self, request, *args, **kwargs):
        """
        generate a PO tracking number
        """
        return response.Response({"code": Order.generate_code()})

    @extend_schema(
        operation_id="prepopulate_po_from_task",
        summary="Pre-populate PO from a Task",
        description=(
            "Given a task_id, return pre-populated PO fields derived from the task's "
            "linked customer order and project. Includes auto-calculated due date based on "
            "vendor lead time (in_hands_date - lead_time_days - 2 buffer days)."
        ),
        parameters=[
            OpenApiParameter(
                "task_id", OpenApiTypes.INT, OpenApiParameter.QUERY, required=True
            ),
        ],
        responses={
            200: {
                "type": "object",
                "properties": {
                    "vendor_id": {"type": "integer"},
                    "vendor_name": {"type": "string"},
                    "vendor_lead_time_days": {"type": "integer"},
                    "items": {"type": "array"},
                    "in_hands_date": {"type": "string"},
                    "due_date": {"type": "string"},
                    "due_date_warning": {"type": "string"},
                    "ship_via": {"type": "string"},
                    "ship_to_address": {"type": "string"},
                    "project_id": {"type": "integer"},
                    "task_id": {"type": "integer"},
                },
            },
            400: {"description": "task_id missing or task not found"},
        },
    )
    @decorators.action(methods=["get"], detail=False, url_path="prepopulate")
    def prepopulate(self, request, *args, **kwargs):
        """
        GET /api/v1/purchase-orders/orders/prepopulate/?task_id=<id>

        Returns pre-populated PO data from the task's linked CO and project.
        Jana uses this to fill the PO form without manual data entry.
        """
        from project.models import Task
        from purchase_order.services.po_prepopulation import POPrePopulator

        task_id = request.query_params.get("task_id")
        if not task_id:
            return response.Response(
                {"error": "task_id query parameter is required."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            task = Task.objects.select_related(
                "project", "customer_order", "purchase_order__vendor"
            ).get(id=task_id)
        except Task.DoesNotExist:
            return response.Response(
                {"error": f"Task {task_id} not found."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        draft = POPrePopulator().build_po_draft(task)
        return response.Response(draft)

    @extend_schema(
        operation_id="extract_and_match_invoice",
        summary="Extract invoice data and match to Purchase Order",
        description="""
        Upload a vendor invoice PDF to:
        1. Extract structured data using AI (GPT-4o-mini vision)
        2. Find the matching Purchase Order by order number/tracking number
        3. Match invoice line items to PO items using fuzzy matching
        4. Return form-compatible response to populate ReceiveShipmentForm

        **Response includes:**
        - purchase_order_id: The matched PO ID
        - vendor_name: Vendor name from PO
        - items: Array of matched items ready for the form with:
          - product/product_label: Product info
          - variant/variant_label: Variant info if applicable
          - quantity: Ordered quantity
          - receive_quantity: Already received
          - adjust_by: Suggested quantity to receive
          - locations: Inventory locations
          - match_confidence: high/medium/low/none
        - warnings: Any issues detected
        - summary: Match statistics
        """,
        request={
            "multipart/form-data": {
                "type": "object",
                "properties": {
                    "file": {
                        "type": "string",
                        "format": "binary",
                        "description": "Invoice PDF file to process",
                    }
                },
                "required": ["file"],
            }
        },
        responses={
            200: OpenApiResponse(description="Successfully matched invoice to PO"),
            400: OpenApiResponse(
                description="Bad request - invalid file or PO not found"
            ),
            500: OpenApiResponse(description="Internal server error"),
        },
        tags=["Purchase Order - Invoice Matching"],
    )
    @decorators.action(
        methods=["post"],
        detail=False,
        url_path="extract-and-match-invoice",
        parser_classes=[MultiPartParser, FormParser],
    )
    def extract_and_match_invoice(self, request, *args, **kwargs):
        """
        Extract invoice data from PDF and match to a Purchase Order.
        Returns form-compatible response.
        """
        # Validate file is present
        if "file" not in request.FILES:
            return response.Response(
                {
                    "success": False,
                    "error": "No file provided. Please upload a PDF file.",
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        uploaded_file = request.FILES["file"]

        # Validate file type
        if not uploaded_file.name.lower().endswith(".pdf"):
            return response.Response(
                {
                    "success": False,
                    "error": "Invalid file type. Only PDF files are supported.",
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            service = InvoiceMatchingService()
            result = service.extract_and_match_nested(uploaded_file, uploaded_file.name)

            is_success = result.get("success", False)
            return response.Response(
                result,
                status=status.HTTP_200_OK
                if is_success
                else status.HTTP_400_BAD_REQUEST,
            )

        except Exception as e:
            return response.Response(
                {"success": False, "error": f"Matching failed: {str(e)}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

    @extend_schema(
        parameters=[
            OpenApiParameter(
                name="project",
                description="Project ID",
                required=False,
                type=OpenApiTypes.INT,
            ),
        ]
    )
    @decorators.action(methods=["get"], detail=False, url_path="vendor-service-items")
    def vendor_service_items(self, request, pk=None):
        qs = OrderVendorServiceFilterSet(
            data=request.GET,
            request=request,
            queryset=OrderVendorService.objects.all(),
        ).qs
        page = self.paginate_queryset(qs)
        serializer = OrderVendorServiceSerializer(page, many=True)
        return self.get_paginated_response(serializer.data)

    @decorators.action(methods=["post"], detail=True, url_path="sync-vendor-order")
    def sync_vendor_order(self, request, *args, **kwargs):
        obj = self.get_object()
        if obj.vendor.integration_code == "ssactivewear":
            SSActiveWearIntegration().sync_order(obj)
        obj.refresh_from_db()
        return response.Response(self.get_serializer(obj).data)

    @decorators.action(methods=["post"], detail=True, url_path="place-on-vendor")
    def place_on_vendor(self, request, *args, **kwargs):
        """
        Place the order on the vendor's system (if applicable).
        """
        obj = self.get_object()
        if obj.vendor.integration_code == "ssactivewear":
            SSActiveWearIntegration().place_order(obj)
        obj.refresh_from_db()
        return response.Response(self.get_serializer(obj).data)


class OrderVendorServiceViewSet(BaseModelViewSet):
    queryset = OrderVendorService.objects.all()
    serializer_class = OrderVendorServiceSerializer
    filterset_class = OrderVendorServiceFilterSet
    http_method_names = ["get"]  # other methods will be available later
