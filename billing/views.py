from rest_framework import decorators, response, status, parsers
from django.db import transaction
from django.db.models import Q
from drf_spectacular.utils import extend_schema, OpenApiResponse
from app.utils.views import BaseModelViewSet
from billing.models import Bill
from billing.filters import BillFilterSet
from billing.permissions import BillPermission
from billing.constants import BillStatusChoices
from billing.serializers import (
    BillSerializer,
    BillListSerializer,
    BillCreateSerializer,
    BillUpdateSerializer,
    BulkCreateBillsRequestSerializer,
    BulkCreateBillsResponseSerializer,
    BulkCreateBillsErrorResponseSerializer,
)
from user.constants import UserRoleChoices
from billing.services.invoice_aggregation import InvoiceAggregationService


class BillViewSet(BaseModelViewSet):
    """
    ViewSet for Bill CRUD operations with role-based access control.

    Permission Logic:
    - CLIENT users: Can only view their own bills, excluding drafts
    - All other users (OWNER, ADMIN, MANAGERS, LEADS): Full access to all bills
    """

    queryset = Bill.objects.select_related("client", "project", "order", "purchase_order").all()
    serializer_class = BillSerializer
    filterset_class = BillFilterSet
    permission_classes = [BillPermission]
    action_serializers = {
        "list": BillListSerializer,
        "create": BillCreateSerializer,
        "update": BillUpdateSerializer,
        "partial_update": BillUpdateSerializer,
    }
    search_fields = ["code", "client__name", "client__email", "notes"]
    ordering_fields = ["bill_date", "due_date", "total_amount", "created_at"]
    ordering = ["-bill_date"]

    def get_queryset(self):
        """
        Filter bills based on user role.

        - CLIENT: Only their own bills, excluding drafts
        - Others: All bills
        """
        queryset = super().get_queryset()
        user = self.request.user

        # If user is a CLIENT, apply restrictions
        if user.role == UserRoleChoices.CLIENT:
            queryset = queryset.filter(
                Q(client=user) & ~Q(status=BillStatusChoices.DRAFT)
            )

        return queryset

    @decorators.action(
        methods=["post"],
        detail=True,
        url_path="mark-as-sent",
        url_name="mark_as_sent",
    )
    def mark_as_sent(self, request, pk=None):
        """Mark bill as sent to client."""
        bill = self.get_object()
        bill.status = "sent"
        bill.is_mailed = True
        bill.save()
        return response.Response(
            {"message": "Bill marked as sent"},
            status=status.HTTP_200_OK
        )

    @decorators.action(
        methods=["post"],
        detail=True,
        url_path="mark-as-paid",
        url_name="mark_as_paid",
    )
    def mark_as_paid(self, request, pk=None):
        """Mark bill as paid."""
        bill = self.get_object()
        bill.status = "paid"
        bill.save()
        return response.Response(
            {"message": "Bill marked as paid"},
            status=status.HTTP_200_OK
        )

    @decorators.action(
        methods=["post"],
        detail=True,
        url_path="approve",
        url_name="approve",
    )
    def approve(self, request, pk=None):
        """Approve a draft bill."""
        bill = self.get_object()
        if bill.status != "draft":
            return response.Response(
                {"error": "Only draft bills can be approved"},
                status=status.HTTP_400_BAD_REQUEST
            )
        bill.status = "approved"
        bill.save()
        return response.Response(
            {"message": "Bill approved"},
            status=status.HTTP_200_OK
        )

    @decorators.action(
        methods=["post"],
        detail=True,
        url_path="cancel",
        url_name="cancel",
    )
    def cancel(self, request, pk=None):
        """Cancel a bill."""
        bill = self.get_object()
        if bill.status == "paid":
            return response.Response(
                {"error": "Cannot cancel a paid bill"},
                status=status.HTTP_400_BAD_REQUEST
            )
        bill.status = "cancelled"
        bill.save()
        return response.Response(
            {"message": "Bill cancelled"},
            status=status.HTTP_200_OK
        )

    @decorators.action(
        methods=["post"],
        detail=True,
        url_path="upload-pdf",
        url_name="upload_pdf",
        parser_classes=[parsers.MultiPartParser, parsers.FormParser],
    )
    def upload_pdf(self, request, pk=None):
        """
        Upload PDF file to bill.

        Expected form data:
        - file: PDF file
        - details: (optional) Description of the file
        """
        bill = self.get_object()

        pdf_file = request.FILES.get("file")
        if not pdf_file:
            return response.Response(
                {"error": "No file provided"},
                status=status.HTTP_400_BAD_REQUEST
            )

        details = request.data.get("details", f"Invoice PDF - {bill.code}")

        try:
            asset = bill.attach_pdf(pdf_file, details=details)
            return response.Response(
                {
                    "message": "PDF uploaded successfully",
                    "asset_id": asset.id,
                    "file_url": asset.file.url,
                },
                status=status.HTTP_201_CREATED
            )
        except Exception as e:
            return response.Response(
                {"error": str(e)},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )

    @decorators.action(
        methods=["get"],
        detail=True,
        url_path="assets",
        url_name="list_assets",
    )
    def list_assets(self, request, pk=None):
        """Get all assets attached to this bill."""
        bill = self.get_object()
        assets_data = [
            {
                "id": asset.id,
                "file_url": asset.file.url,
                "file_type": asset.file_type,
                "asset_type": asset.asset_type,
                "details": asset.details,
                "tags": asset.tags,
                "created_at": asset.created_at,
            }
            for asset in bill.assets.all()
        ]
        return response.Response(
            {"count": len(assets_data), "assets": assets_data},
            status=status.HTTP_200_OK
        )

    @extend_schema(
        operation_id="bulk_create_bills",
        summary="Bulk Create Bills",
        description="""
        Create multiple bills in a single atomic transaction.

        **Features:**
        - Validates all bills before creating any
        - Creates all bills or none (atomic transaction)
        - Auto-generates unique bill codes (INV-00001, INV-00002, etc.)
        - Returns detailed validation errors if any bill is invalid

        **Request Body:**
        Provide an array of bills to create. Each bill requires:
        - `client` (required): Client ID
        - `line_items` (optional): Array of line items with product details
        - `subtotal`, `tax_amount`, `total_amount`: Financial calculations
        - `project`, `order`, `purchase_order` (optional): Related entities
        - `due_date`, `notes` (optional): Additional information

        **Success Response:**
        Returns all created bills with full details including auto-generated codes.

        **Error Response:**
        If any bill fails validation, returns detailed errors for each invalid bill.
        No bills are created if validation fails.
        """,
        request=BulkCreateBillsRequestSerializer,
        responses={
            201: OpenApiResponse(
                response=BulkCreateBillsResponseSerializer,
                description="Bills created successfully"
            ),
            400: OpenApiResponse(
                response=BulkCreateBillsErrorResponseSerializer,
                description="Validation failed or invalid request"
            ),
            500: OpenApiResponse(
                response=BulkCreateBillsErrorResponseSerializer,
                description="Server error during bill creation"
            ),
        },
        tags=["Bills - Bulk Operations"],
    )
    @decorators.action(
        methods=["post"],
        detail=False,
        url_path="bulk-create",
        url_name="bulk_create",
    )
    def bulk_create(self, request):
        """Create multiple bills in a single atomic transaction."""
        bills_data = request.data.get("bills", [])

        if not bills_data:
            return response.Response(
                {"success": False, "error": "No bills provided. Include 'bills' array in request body."},
                status=status.HTTP_400_BAD_REQUEST
            )

        if not isinstance(bills_data, list):
            return response.Response(
                {"success": False, "error": "'bills' must be an array of bill objects."},
                status=status.HTTP_400_BAD_REQUEST
            )

        # Validate all bills first
        serializers = []
        errors = []
        for idx, bill_data in enumerate(bills_data):
            serializer = BillCreateSerializer(data=bill_data)
            if serializer.is_valid():
                serializers.append(serializer)
            else:
                errors.append({
                    "index": idx,
                    "data": bill_data,
                    "errors": serializer.errors
                })

        # If any validation errors, return them without creating anything
        if errors:
            return response.Response(
                {
                    "success": False,
                    "error": "Validation failed for some bills",
                    "invalid_bills": errors,
                    "valid_count": len(serializers),
                    "invalid_count": len(errors)
                },
                status=status.HTTP_400_BAD_REQUEST
            )

        # All valid - create all bills in a transaction
        created_bills = []
        try:
            with transaction.atomic():
                for serializer in serializers:
                    bill = serializer.save()
                    created_bills.append(bill)

            # Serialize created bills for response
            response_serializer = BillSerializer(created_bills, many=True)

            return response.Response(
                {
                    "success": True,
                    "created_count": len(created_bills),
                    "bills": response_serializer.data
                },
                status=status.HTTP_201_CREATED
            )

        except Exception as e:
            return response.Response(
                {
                    "success": False,
                    "error": f"Failed to create bills: {str(e)}"
                },
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )

    @extend_schema(
        operation_id="aggregate_invoices_for_billing",
        summary="Aggregate Multiple Vendor Invoices for Client Billing",
        description="""
        Upload multiple vendor invoice PDFs to extract and aggregate data for billing.

        **Process:**
        1. Extract structured data from each PDF using AI (GPT-4o-mini vision)
        2. Find the matching Purchase Order for each invoice
        3. Match line items to PO items using SKU, product name, color/size
        4. Back-track to Sell Orders and Clients
        5. Group all products by Client

        **Response Structure:**
        - Grouped by client, then by sell order, then by product
        - Each product shows ALL invoices it appeared in with pricing
        - Totals calculated per product and per client

        **Use Case:**
        Preview aggregated invoice data before creating client bills.
        This endpoint does NOT create Bill records - it only returns JSON for visualization.
        """,
        request={
            "multipart/form-data": {
                "type": "object",
                "properties": {
                    "files": {
                        "type": "array",
                        "items": {"type": "string", "format": "binary"},
                        "description": "Multiple vendor invoice PDF files",
                    }
                },
                "required": ["files"],
            }
        },
        responses={
            200: OpenApiResponse(description="Successfully processed and aggregated invoices"),
            400: OpenApiResponse(description="Bad request - no files or invalid file type"),
            500: OpenApiResponse(description="Server error during processing"),
        },
        tags=["Bills - Invoice Aggregation"],
    )
    @decorators.action(
        methods=["post"],
        detail=False,
        url_path="aggregate-invoices-for-billing",
        url_name="aggregate_invoices_for_billing",
        parser_classes=[parsers.MultiPartParser, parsers.FormParser],
    )
    def aggregate_invoices_for_billing(self, request, *args, **kwargs):
        """
        Upload multiple vendor invoice PDFs and aggregate data grouped by client.

        Returns JSON preview for billing visualization - does NOT create Bill records.
        """
        files = request.FILES.getlist("files")

        if not files:
            return response.Response(
                {"success": False, "error": "No files provided. Upload one or more PDF files."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Validate all files are PDFs
        for f in files:
            if not f.name.lower().endswith(".pdf"):
                return response.Response(
                    {"success": False, "error": f"Invalid file type: {f.name}. Only PDF files are supported."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

        try:
            service = InvoiceAggregationService()
            result = service.aggregate_invoices(files)
            return response.Response(result, status=status.HTTP_200_OK)

        except Exception as e:
            return response.Response(
                {"success": False, "error": f"Processing failed: {str(e)}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )
