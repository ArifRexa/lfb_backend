import os
from decimal import Decimal

import requests
from django.db import transaction
from django.db.models import Case, F, Prefetch, Q, Sum, When
from django.db.models.functions import Coalesce
from django.shortcuts import redirect
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, OpenApiResponse, extend_schema
from quickbooks.exceptions import QuickbooksException
from rest_framework import decorators, parsers, response, status
from rest_framework.exceptions import ValidationError

from ai_agents.services.general_invoice_extractor import GeneralInvoiceExtractionService
from app.utils.pagination import DummyPagination
from app.utils.views import BaseListView, BaseModelViewSet
from billing.constants import BillStatusChoices
from billing.filters import InvoiceFilterSet, PayableBillFilterSet
from billing.integrations.quickbooks import (
    create_qbo_invoice,
    get_authorization_url,
    get_qbo_client,
    get_qbo_invoice,
)
from billing.models import Bill, Invoice, PayableBill
from billing.permissions import BillPermission
from billing.serializers import (
    BillableOrderItemSerializer,
    BillableProjectSerializer,
    BillCreateSerializer,
    BillListSerializer,
    BillSerializer,
    BillUpdateSerializer,
    BulkCreateBillsErrorResponseSerializer,
    BulkCreateBillsRequestSerializer,
    BulkCreateBillsResponseSerializer,
    InvoiceSerializer,
    PayableBillSerializer,
    VendorInvoiceAssetSerializer,
)
from billing.services.invoice_aggregation import InvoiceAggregationService
from billing.tasks import send_bill_email_task
from client.models import OrderItem
from project.constants import ProjectProposalStatusChoices, ProjectStatusChoices
from project.filters import ProjectFilterSet
from project.models import Project
from purchase_order.constants import VendorTypeChoices
from purchase_order.models import OrderItem as PurchaseOrderItem
from user.constants import UserRoleChoices

# Supported file extensions for invoice extraction
SUPPORTED_INVOICE_EXTENSIONS = {
    ".pdf",
    ".png",
    ".jpg",
    ".jpeg",
    ".webp",
    ".gif",
    ".bmp",
}


# class OLDBillViewSet(BaseModelViewSet):
#     """
#     ViewSet for Bill CRUD operations with role-based access control.

#     Permission Logic:
#     - CLIENT users: Can only view their own bills, excluding drafts
#     - All other users (OWNER, ADMIN, MANAGERS, LEADS): Full access to all bills
#     """

#     queryset = (
#         Bill.objects.select_related(
#             "client", "project", "order", "ship_to_address", "billing_address"
#         )
#         .prefetch_related("purchase_orders")
#         .all()
#     )
#     serializer_class = BillSerializer
#     filterset_class = BillFilterSet
#     permission_classes = [BillPermission]
#     action_serializers = {
#         "list": BillListSerializer,
#         "create": BillCreateSerializer,
#         "update": BillUpdateSerializer,
#         "partial_update": BillUpdateSerializer,
#     }
#     search_fields = ["code", "client__name", "client__email", "notes"]
#     ordering_fields = ["bill_date", "due_date", "total_amount", "created_at"]
#     ordering = ["-created_at"]

#     def get_queryset(self):
#         """
#         Filter bills based on user role.

#         - CLIENT: Only their own bills, excluding drafts
#         - Others: All bills
#         """
#         queryset = super().get_queryset()
#         user = self.request.user

#         # If user is a CLIENT, apply restrictions
#         if user.role == UserRoleChoices.CLIENT:
#             queryset = queryset.filter(
#                 Q(client=user) & ~Q(status=BillStatusChoices.DRAFT)
#             )

#         return queryset

#     @extend_schema(
#         operation_id="send_to_client",
#         summary="Send Bill to Client",
#         description="""
#         Complete workflow to send bill to client in ONE API call.

#         **This endpoint does:**
#         1. Receives the bill PDF generated from frontend
#         2. Attaches the PDF to the bill as an asset
#         3. Updates bill status to "sent"
#         4. Sets is_mailed=True and sent_at timestamp
#         5. Triggers Celery task to email the PDF to the client

#         **Request:**
#         - file: PDF file (required)
#         - details: Description (optional, defaults to "Client Bill PDF - {code}")

#         **Response:**
#         Returns updated bill details and email task status.
#         """,
#         request={
#             "multipart/form-data": {
#                 "type": "object",
#                 "properties": {
#                     "file": {
#                         "type": "string",
#                         "format": "binary",
#                         "description": "Bill PDF file",
#                     },
#                     "details": {
#                         "type": "string",
#                         "description": "Optional description",
#                     },
#                 },
#                 "required": ["file"],
#             }
#         },
#         responses={
#             200: OpenApiResponse(description="Bill sent to client successfully"),
#             400: OpenApiResponse(description="No file provided or invalid file type"),
#             404: OpenApiResponse(description="Bill not found"),
#         },
#         tags=["Bills - Client Communication"],
#     )
#     @decorators.action(
#         methods=["post"],
#         detail=True,
#         url_path="send-to-client",
#         url_name="send_to_client",
#         parser_classes=[parsers.MultiPartParser, parsers.FormParser],
#     )
#     def send_to_client(self, request, pk=None):
#         """
#         Send bill to client: upload PDF, update status, trigger email.

#         This is a complete workflow in one API call.
#         """
#         bill = self.get_object()

#         # Get PDF file
#         pdf_file = request.FILES.get("file")
#         if not pdf_file:
#             return response.Response(
#                 {"success": False, "error": "No file provided"},
#                 status=status.HTTP_400_BAD_REQUEST,
#             )

#         # Validate file is PDF
#         if not pdf_file.name.lower().endswith(".pdf"):
#             return response.Response(
#                 {"success": False, "error": "Only PDF files are supported"},
#                 status=status.HTTP_400_BAD_REQUEST,
#             )

#         details = request.data.get("details", f"Client Bill PDF - {bill.code}")

#         try:
#             # 1. Attach PDF to bill
#             asset = bill.attach_pdf(pdf_file, details=details)

#             # 2. Update bill status
#             bill.status = BillStatusChoices.SENT
#             bill.is_mailed = True
#             bill.save()

#             # 3. Trigger email task
#             task = send_bill_email_task.delay(
#                 bill_id=bill.id,
#                 recipient_email=bill.client.email,
#                 recipient_name=bill.client.name,
#                 bill_pdf_url=asset.file.url,
#             )

#             return response.Response(
#                 {
#                     "success": True,
#                     "message": "Bill sent to client successfully",
#                     "bill": {
#                         "id": bill.id,
#                         "code": bill.code,
#                         "status": bill.status,
#                         "is_mailed": bill.is_mailed,
#                         "sent_at": bill.sent_at,
#                     },
#                     "asset": {
#                         "id": asset.id,
#                         "file_url": asset.file.url,
#                     },
#                     "email_task_id": task.id,
#                 },
#                 status=status.HTTP_200_OK,
#             )

#         except Exception as e:
#             return response.Response(
#                 {"success": False, "error": str(e)},
#                 status=status.HTTP_500_INTERNAL_SERVER_ERROR,
#             )

#     @decorators.action(
#         methods=["post"],
#         detail=True,
#         url_path="mark-as-sent",
#         url_name="mark_as_sent",
#     )
#     def mark_as_sent(self, request, pk=None):
#         """
#         Mark bill as sent (without sending email).

#         Use this if you manually sent the bill and just want to update the status.
#         For automatic sending, use /send-to-client/ instead.
#         """
#         bill = self.get_object()
#         bill.status = BillStatusChoices.SENT
#         bill.is_mailed = True
#         bill.save()
#         return response.Response(
#             {"message": "Bill marked as sent"}, status=status.HTTP_200_OK
#         )

#     @decorators.action(
#         methods=["post"],
#         detail=True,
#         url_path="mark-as-paid",
#         url_name="mark_as_paid",
#     )
#     def mark_as_paid(self, request, pk=None):
#         """Mark bill as paid."""
#         bill = self.get_object()
#         bill.status = "paid"
#         bill.save()
#         return response.Response(
#             {"message": "Bill marked as paid"}, status=status.HTTP_200_OK
#         )

#     @decorators.action(
#         methods=["post"],
#         detail=True,
#         url_path="approve",
#         url_name="approve",
#     )
#     def approve(self, request, pk=None):
#         """Approve a draft bill."""
#         bill = self.get_object()
#         if bill.status != "draft":
#             return response.Response(
#                 {"error": "Only draft bills can be approved"},
#                 status=status.HTTP_400_BAD_REQUEST,
#             )
#         bill.status = "approved"
#         bill.save()
#         return response.Response(
#             {"message": "Bill approved"}, status=status.HTTP_200_OK
#         )

#     @decorators.action(
#         methods=["post"],
#         detail=True,
#         url_path="cancel",
#         url_name="cancel",
#     )
#     def cancel(self, request, pk=None):
#         """Cancel a bill."""
#         bill = self.get_object()
#         if bill.status == "paid":
#             return response.Response(
#                 {"error": "Cannot cancel a paid bill"},
#                 status=status.HTTP_400_BAD_REQUEST,
#             )
#         bill.status = "cancelled"
#         bill.save()
#         return response.Response(
#             {"message": "Bill cancelled"}, status=status.HTTP_200_OK
#         )

#     @decorators.action(
#         methods=["get"],
#         detail=True,
#         url_path="assets",
#         url_name="list_assets",
#     )
#     def list_assets(self, request, pk=None):
#         """Get all assets attached to this bill."""
#         bill = self.get_object()
#         assets_data = [
#             {
#                 "id": asset.id,
#                 "file_url": asset.file.url,
#                 "file_type": asset.file_type,
#                 "asset_type": asset.asset_type,
#                 "details": asset.details,
#                 "tags": asset.tags,
#                 "created_at": asset.created_at,
#             }
#             for asset in bill.assets.all()
#         ]
#         return response.Response(
#             {"count": len(assets_data), "assets": assets_data},
#             status=status.HTTP_200_OK,
#         )

#     @extend_schema(
#         operation_id="bulk_create_bills",
#         summary="Bulk Create Bills",
#         description="""
#         Create multiple bills in a single atomic transaction.

#         **Features:**
#         - Validates all bills before creating any
#         - Creates all bills or none (atomic transaction)
#         - Auto-generates unique bill codes (INV-00001, INV-00002, etc.)
#         - Returns detailed validation errors if any bill is invalid

#         **Request Body:**
#         Provide an array of bills to create. Each bill requires:
#         - `client` (required): Client ID
#         - `line_items` (optional): Array of line items with product details
#         - `subtotal`, `tax_amount`, `total_amount`: Financial calculations
#         - `project`, `order`, `purchase_order` (optional): Related entities
#         - `due_date`, `notes` (optional): Additional information

#         **Success Response:**
#         Returns all created bills with full details including auto-generated codes.

#         **Error Response:**
#         If any bill fails validation, returns detailed errors for each invalid bill.
#         No bills are created if validation fails.
#         """,
#         request=BulkCreateBillsRequestSerializer,
#         responses={
#             201: OpenApiResponse(
#                 response=BulkCreateBillsResponseSerializer,
#                 description="Bills created successfully",
#             ),
#             400: OpenApiResponse(
#                 response=BulkCreateBillsErrorResponseSerializer,
#                 description="Validation failed or invalid request",
#             ),
#             500: OpenApiResponse(
#                 response=BulkCreateBillsErrorResponseSerializer,
#                 description="Server error during bill creation",
#             ),
#         },
#         tags=["Bills - Bulk Operations"],
#     )
#     @decorators.action(
#         methods=["post"],
#         detail=False,
#         url_path="bulk-create",
#         url_name="bulk_create",
#     )
#     def bulk_create(self, request):
#         """Create multiple bills in a single atomic transaction."""
#         bills_data = request.data.get("bills", [])
#         vendor_invoice_asset_ids = request.data.get("vendor_invoice_asset_ids", [])

#         if not bills_data:
#             return response.Response(
#                 {
#                     "success": False,
#                     "error": "No bills provided. Include 'bills' array in request body.",
#                 },
#                 status=status.HTTP_400_BAD_REQUEST,
#             )

#         if not isinstance(bills_data, list):
#             return response.Response(
#                 {
#                     "success": False,
#                     "error": "'bills' must be an array of bill objects.",
#                 },
#                 status=status.HTTP_400_BAD_REQUEST,
#             )

#         # Validate vendor invoice assets exist if provided
#         vendor_invoice_assets = []
#         if vendor_invoice_asset_ids:
#             from library.models import Asset

#             vendor_invoice_assets = Asset.objects.filter(
#                 id__in=vendor_invoice_asset_ids
#             )
#             if vendor_invoice_assets.count() != len(vendor_invoice_asset_ids):
#                 found_ids = set(vendor_invoice_assets.values_list("id", flat=True))
#                 missing_ids = set(vendor_invoice_asset_ids) - found_ids
#                 return response.Response(
#                     {
#                         "success": False,
#                         "error": f"Vendor invoice assets not found: {list(missing_ids)}",
#                     },
#                     status=status.HTTP_404_NOT_FOUND,
#                 )

#         # Validate all bills first
#         serializers = []
#         errors = []
#         for idx, bill_data in enumerate(bills_data):
#             serializer = BillCreateSerializer(data=bill_data)
#             if serializer.is_valid():
#                 serializers.append(serializer)
#             else:
#                 errors.append(
#                     {"index": idx, "data": bill_data, "errors": serializer.errors}
#                 )

#         # If any validation errors, return them without creating anything
#         if errors:
#             return response.Response(
#                 {
#                     "success": False,
#                     "error": "Validation failed for some bills",
#                     "invalid_bills": errors,
#                     "valid_count": len(serializers),
#                     "invalid_count": len(errors),
#                 },
#                 status=status.HTTP_400_BAD_REQUEST,
#             )

#         # All valid - create all bills in a transaction
#         created_bills = []
#         try:
#             with transaction.atomic():
#                 for serializer in serializers:
#                     bill = serializer.save()
#                     created_bills.append(bill)

#                     # Link vendor invoices to this bill
#                     if vendor_invoice_assets:
#                         for asset in vendor_invoice_assets:
#                             bill.attach_vendor_invoice(asset)

#             # Serialize created bills for response
#             response_serializer = BillSerializer(created_bills, many=True)

#             return response.Response(
#                 {
#                     "success": True,
#                     "created_count": len(created_bills),
#                     "bills": response_serializer.data,
#                 },
#                 status=status.HTTP_201_CREATED,
#             )

#         except Exception as e:
#             return response.Response(
#                 {"success": False, "error": f"Failed to create bills: {str(e)}"},
#                 status=status.HTTP_500_INTERNAL_SERVER_ERROR,
#             )

#     @extend_schema(
#         operation_id="aggregate_invoices_for_billing",
#         summary="Aggregate Multiple Vendor Invoices for Client Billing",
#         description="""
#         Upload multiple vendor invoices (PDF or images) to extract and aggregate data for billing.

#         **Supported File Types:**
#         - PDF files (.pdf)
#         - Images: PNG, JPG, JPEG, WebP, GIF, BMP

#         **Process:**
#         1. Extract structured data from each file using AI (GPT-4o-mini vision)
#         2. Find the matching Purchase Order for each invoice
#         3. Match line items to PO items using SKU, product name, color/size
#         4. Back-track to Sell Orders and Clients
#         5. Group all products by Client

#         **Response Structure:**
#         - Grouped by client, then by sell order, then by product
#         - Each product shows ALL invoices it appeared in with pricing
#         - Totals calculated per product and per client

#         **Use Case:**
#         Preview aggregated invoice data before creating client bills.
#         This endpoint does NOT create Bill records - it only returns JSON for visualization.
#         """,
#         request={
#             "multipart/form-data": {
#                 "type": "object",
#                 "properties": {
#                     "files": {
#                         "type": "array",
#                         "items": {"type": "string", "format": "binary"},
#                         "description": "Multiple vendor invoice files (PDF or images: PNG, JPG, JPEG, WebP, GIF, BMP)",
#                     }
#                 },
#                 "required": ["files"],
#             }
#         },
#         responses={
#             200: OpenApiResponse(
#                 description="Successfully processed and aggregated invoices"
#             ),
#             400: OpenApiResponse(
#                 description="Bad request - no files or invalid file type"
#             ),
#             500: OpenApiResponse(description="Server error during processing"),
#         },
#         tags=["Bills - Invoice Aggregation"],
#     )
#     @decorators.action(
#         methods=["post"],
#         detail=False,
#         url_path="aggregate-invoices-for-billing",
#         url_name="aggregate_invoices_for_billing",
#         parser_classes=[parsers.MultiPartParser, parsers.FormParser],
#     )
#     def aggregate_invoices_for_billing(self, request, *args, **kwargs):
#         """
#         Upload multiple vendor invoices (PDF or images) and aggregate data grouped by client.

#         Returns JSON preview for billing visualization - does NOT create Bill records.
#         """
#         files = request.FILES.getlist("files")

#         if not files:
#             return response.Response(
#                 {
#                     "success": False,
#                     "error": "No files provided. Upload one or more files (PDF or images).",
#                 },
#                 status=status.HTTP_400_BAD_REQUEST,
#             )

#         # Validate all files are supported types (PDF or images)
#         for f in files:
#             file_ext = os.path.splitext(f.name.lower())[1]
#             if file_ext not in SUPPORTED_INVOICE_EXTENSIONS:
#                 return response.Response(
#                     {
#                         "success": False,
#                         "error": f"Invalid file type: {f.name}. Supported types: PDF, PNG, JPG, JPEG, WebP, GIF, BMP",
#                     },
#                     status=status.HTTP_400_BAD_REQUEST,
#                 )

#         try:
#             service = InvoiceAggregationService()
#             result = service.aggregate_invoices(files)
#             return response.Response(result, status=status.HTTP_200_OK)

#         except Exception as e:
#             return response.Response(
#                 {"success": False, "error": f"Processing failed: {str(e)}"},
#                 status=status.HTTP_500_INTERNAL_SERVER_ERROR,
#             )

#     @extend_schema(
#         operation_id="list_vendor_invoices",
#         summary="List Vendor Invoices for Bill",
#         description="""
#         Get all vendor invoice assets linked to this bill.

#         Returns only the vendor invoices (not the final bill PDFs).
#         """,
#         responses={
#             200: OpenApiResponse(
#                 response=VendorInvoiceAssetSerializer(many=True),
#                 description="List of vendor invoice assets",
#             ),
#         },
#         tags=["Bills - Vendor Invoice Management"],
#     )
#     @decorators.action(
#         methods=["get"],
#         detail=True,
#         url_path="vendor-invoices",
#         url_name="list_vendor_invoices",
#     )
#     def list_vendor_invoices(self, request, pk=None):
#         """Get all vendor invoice assets linked to this bill."""
#         bill = self.get_object()
#         vendor_invoices = bill.get_vendor_invoices()

#         vendor_invoices_data = [
#             {
#                 "id": asset.id,
#                 "file_url": asset.file.url,
#                 "file_type": asset.file_type,
#                 "asset_type": asset.asset_type,
#                 "details": asset.details,
#                 "tags": asset.tags,
#                 "created_at": asset.created_at,
#             }
#             for asset in vendor_invoices
#         ]

#         return response.Response(
#             {
#                 "count": len(vendor_invoices_data),
#                 "vendor_invoices": vendor_invoices_data,
#             },
#             status=status.HTTP_200_OK,
#         )

#     @extend_schema(
#         operation_id="list_bill_pdfs",
#         summary="List Bill PDFs Only",
#         description="""
#         Get only the final bill PDF assets (excludes vendor invoices).

#         This endpoint returns PDFs that are directly attached to this bill
#         (like the final client-facing invoice), not the vendor invoices used
#         to create this bill.
#         """,
#         responses={
#             200: OpenApiResponse(
#                 response=VendorInvoiceAssetSerializer(many=True),
#                 description="List of bill PDF assets",
#             ),
#         },
#         tags=["Bills - Vendor Invoice Management"],
#     )
#     @decorators.action(
#         methods=["get"],
#         detail=True,
#         url_path="bill-pdfs",
#         url_name="list_bill_pdfs",
#     )
#     def list_bill_pdfs(self, request, pk=None):
#         """Get only the final bill PDF assets (not vendor invoices)."""
#         bill = self.get_object()
#         bill_pdfs = bill.get_bill_pdfs()

#         bill_pdfs_data = [
#             {
#                 "id": asset.id,
#                 "file_url": asset.file.url,
#                 "file_type": asset.file_type,
#                 "asset_type": asset.asset_type,
#                 "details": asset.details,
#                 "tags": asset.tags,
#                 "created_at": asset.created_at,
#             }
#             for asset in bill_pdfs
#         ]

#         return response.Response(
#             {"count": len(bill_pdfs_data), "bill_pdfs": bill_pdfs_data},
#             status=status.HTTP_200_OK,
#         )

#     @extend_schema(
#         operation_id="extract_general_invoice",
#         summary="Extract Data from Any Invoice (General Purpose)",
#         description="""
#         Extract billing information from ANY type of invoice (PDF or image).

#         **Supported File Types:**
#         - PDF files (.pdf)
#         - Images: PNG, JPG, JPEG, WebP, GIF, BMP

#         **Supported Invoice Types:**
#         - Subscription invoices (ChatGPT, Netflix, Spotify, etc.)
#         - Cloud service invoices (AWS, Google Cloud, Azure, DigitalOcean)
#         - Advertising platform invoices (Google Ads, Facebook Ads, LinkedIn Ads)
#         - Software licenses (Microsoft 365, Adobe Creative Cloud)
#         - Domain/hosting invoices (GoDaddy, Namecheap, Cloudflare)
#         - Any other service or subscription invoice

#         **This endpoint is NOT tied to Purchase Orders or Products.**
#         Use this when you want to add external charges/services to a client's bill.

#         **Response Structure:**
#         ```json
#         {
#             "success": true,
#             "data": {
#                 "vendor_name": "OpenAI",
#                 "invoice_number": "INV-2026-001234",
#                 "invoice_date": "2026-01-01",
#                 "currency": "USD",
#                 "line_items": [
#                     {
#                         "description": "ChatGPT Plus Subscription - January 2026",
#                         "quantity": 1,
#                         "unit_price": "20.00",
#                         "amount": "20.00"
#                     }
#                 ],
#                 "totals": {
#                     "subtotal": "20.00",
#                     "tax_amount": "0.00",
#                     "total": "20.00"
#                 }
#             }
#         }
#         ```

#         **Use Case:**
#         1. Upload any invoice (Google Ads, ChatGPT, etc.) as PDF or image
#         2. Get extracted line items and amounts
#         3. Use this data to add items to a client's bill as vendor services
#         """,
#         request={
#             "multipart/form-data": {
#                 "type": "object",
#                 "properties": {
#                     "file": {
#                         "type": "string",
#                         "format": "binary",
#                         "description": "Invoice file (PDF or image: PNG, JPG, JPEG, WebP, GIF, BMP)",
#                     }
#                 },
#                 "required": ["file"],
#             }
#         },
#         responses={
#             200: OpenApiResponse(description="Successfully extracted invoice data"),
#             400: OpenApiResponse(
#                 description="Bad request - no file or invalid file type"
#             ),
#             500: OpenApiResponse(description="Server error during extraction"),
#         },
#         tags=["Bills - Invoice Extraction"],
#     )
#     @decorators.action(
#         methods=["post"],
#         detail=False,
#         url_path="extract-general-invoice",
#         url_name="extract_general_invoice",
#         parser_classes=[parsers.MultiPartParser, parsers.FormParser],
#     )
#     def extract_general_invoice(self, request, *args, **kwargs):
#         """
#         Extract billing data from any invoice (PDF or image).

#         This is a general-purpose invoice extractor that works with ANY invoice type,
#         not just vendor invoices tied to Purchase Orders.

#         Supports: PDF, PNG, JPG, JPEG, WebP, GIF, BMP

#         Returns extracted line items that can be added to bills as additional services.
#         """
#         file = request.FILES.get("file")

#         if not file:
#             return response.Response(
#                 {
#                     "success": False,
#                     "error": "No file provided. Upload a PDF or image file.",
#                 },
#                 status=status.HTTP_400_BAD_REQUEST,
#             )

#         file_ext = os.path.splitext(file.name.lower())[1]
#         if file_ext not in SUPPORTED_INVOICE_EXTENSIONS:
#             return response.Response(
#                 {
#                     "success": False,
#                     "error": f"Invalid file type: {file.name}. Supported types: PDF, PNG, JPG, JPEG, WebP, GIF, BMP",
#                 },
#                 status=status.HTTP_400_BAD_REQUEST,
#             )

#         try:
#             service = GeneralInvoiceExtractionService()
#             result = service.extract_from_file_object(file, file.name)

#             # Convert Pydantic model to dict for JSON response
#             return response.Response(
#                 {
#                     "success": True,
#                     "data": result.model_dump(mode="json"),
#                 },
#                 status=status.HTTP_200_OK,
#             )

#         except Exception as e:
#             return response.Response(
#                 {"success": False, "error": f"Extraction failed: {str(e)}"},
#                 status=status.HTTP_500_INTERNAL_SERVER_ERROR,
#             )

#     @extend_schema(
#         operation_id="get_quickbooks_expenses",
#         summary="Get QuickBooks Expenses/Bills",
#         description="""
#         Retrieve expenses/bills from QuickBooks.

#         This endpoint queries QuickBooks for bill records and returns them in a standardized format.
#         Requires valid QuickBooks credentials to be configured in environment variables.
#         """,
#         responses={
#             200: OpenApiResponse(
#                 response={
#                     "type": "object",
#                     "properties": {
#                         "success": {"type": "boolean"},
#                         "expenses": {"type": "array", "items": {"type": "object"}},
#                         "count": {"type": "integer"},
#                     },
#                 },
#                 description="Successfully retrieved expenses from QuickBooks",
#             ),
#             400: OpenApiResponse(
#                 description="Bad request - missing credentials or invalid parameters"
#             ),
#             401: OpenApiResponse(
#                 description="Unauthorized - invalid or expired QuickBooks token"
#             ),
#             500: OpenApiResponse(
#                 description="Server error during QuickBooks API request"
#             ),
#         },
#         tags=["Bills - QuickBooks Integration"],
#     )
#     @decorators.action(
#         methods=["get"],
#         detail=False,
#         url_path="expenses",
#         url_name="expenses",
#     )
#     def get_quickbooks_expenses(self, request):
#         """
#         GET endpoint to retrieve expenses/bills from QuickBooks.

#         Queries QuickBooks for bill records and returns them in a standardized format.
#         """
#         # Get company ID and access token
#         company_id = os.getenv("QUICKBOOKS_COMPANY_ID")
#         access_token = get_valid_access_token()

#         if not company_id or not access_token:
#             return response.Response(
#                 {
#                     "success": False,
#                     "error": "Missing QuickBooks credentials. Please check your environment variables.",
#                 },
#                 status=status.HTTP_400_BAD_REQUEST,
#             )

#         # Get query parameters
#         query_params = request.query_params
#         limit = query_params.get("limit", "100")
#         offset = query_params.get("offset", "0")

#         # Build the query - by default, get all bills
#         base_query = "select * from Bill"

#         # Add pagination if needed
#         paginated_query = f"{base_query} STARTPOSITION {offset} MAXRESULTS {limit}"

#         url = f"https://sandbox-quickbooks.api.intuit.com/v3/company/{company_id}/query"

#         headers = {
#             "Accept": "application/json",
#             "Authorization": f"Bearer {access_token}",
#         }

#         params = {"query": paginated_query, "minorversion": "75"}

#         try:
#             qb_response = requests.get(url, headers=headers, params=params, timeout=30)

#             if qb_response.status_code == 200:
#                 data = qb_response.json()
#                 expenses = data.get("QueryResponse", {}).get("Bill", [])

#                 # Standardize the expense data format
#                 standardized_expenses = []
#                 for expense in expenses:
#                     standardized_expense = self._standardize_expense_format(expense)
#                     standardized_expenses.append(standardized_expense)

#                 return response.Response(
#                     {
#                         "success": True,
#                         "expenses": standardized_expenses,
#                         "count": len(standardized_expenses),
#                     },
#                     status=status.HTTP_200_OK,
#                 )

#             elif qb_response.status_code == 401:
#                 return response.Response(
#                     {
#                         "success": False,
#                         "error": "Authentication failed - QuickBooks access token has expired. Please update your token.",
#                     },
#                     status=status.HTTP_401_UNAUTHORIZED,
#                 )

#             else:
#                 return response.Response(
#                     {
#                         "success": False,
#                         "error": f"Failed to retrieve expenses from QuickBooks: {qb_response.status_code}",
#                     },
#                     status=status.HTTP_500_INTERNAL_SERVER_ERROR,
#                 )

#         except requests.exceptions.Timeout:
#             return response.Response(
#                 {"success": False, "error": "Request to QuickBooks timed out"},
#                 status=status.HTTP_500_INTERNAL_SERVER_ERROR,
#             )
#         except requests.exceptions.ConnectionError:
#             return response.Response(
#                 {"success": False, "error": "Could not connect to QuickBooks API"},
#                 status=status.HTTP_500_INTERNAL_SERVER_ERROR,
#             )
#         except Exception as e:
#             return response.Response(
#                 {
#                     "success": False,
#                     "error": f"Error retrieving QuickBooks expenses: {str(e)}",
#                 },
#                 status=status.HTTP_500_INTERNAL_SERVER_ERROR,
#             )

#     def _standardize_expense_format(self, expense):
#         """
#         Standardizes QuickBooks expense format to a consistent structure.

#         Args:
#             expense: Raw expense data from QuickBooks API

#         Returns:
#             Standardized expense data
#         """
#         standardized = {
#             "id": expense.get("Id"),
#             "doc_number": expense.get("DocNumber"),
#             "vendor_ref": expense.get("VendorRef", {}).get("name")
#             if expense.get("VendorRef")
#             else None,
#             "vendor_id": expense.get("VendorRef", {}).get("value")
#             if expense.get("VendorRef")
#             else None,
#             "transaction_date": expense.get("TxnDate"),
#             "due_date": expense.get("DueDate"),
#             "total_amount": expense.get("TotalAmt"),
#             "balance": expense.get("Balance"),
#             "currency": expense.get("CurrencyRef", {}).get("name")
#             if expense.get("CurrencyRef")
#             else "USD",
#             "currency_code": expense.get("CurrencyRef", {}).get("value")
#             if expense.get("CurrencyRef")
#             else "USD",
#             "memo": expense.get("PrivateNote"),
#             "line_items": [],
#             "created_at": expense.get("MetaData", {}).get("CreateTime"),
#             "updated_at": expense.get("MetaData", {}).get("LastUpdatedTime"),
#             "sync_token": expense.get("SyncToken"),
#         }

#         # Process line items
#         for line in expense.get("Line", []):
#             line_item = {
#                 "id": line.get("Id"),
#                 "description": line.get("Description"),
#                 "amount": line.get("Amount"),
#                 "detail_type": line.get("DetailType"),
#             }

#             # Add specific detail based on DetailType
#             if line.get("DetailType") == "AccountBasedExpenseLineDetail":
#                 account_detail = line.get("AccountBasedExpenseLineDetail", {})
#                 line_item["account_ref"] = account_detail.get("AccountRef", {}).get(
#                     "name"
#                 )
#                 line_item["account_id"] = account_detail.get("AccountRef", {}).get(
#                     "value"
#                 )
#                 line_item["billable_status"] = account_detail.get("BillableStatus")
#                 line_item["customer_ref"] = account_detail.get("CustomerRef", {}).get(
#                     "name"
#                 )
#                 line_item["customer_id"] = account_detail.get("CustomerRef", {}).get(
#                     "value"
#                 )
#             elif line.get("DetailType") == "ItemBasedExpenseLineDetail":
#                 item_detail = line.get("ItemBasedExpenseLineDetail", {})
#                 line_item["item_ref"] = item_detail.get("ItemRef", {}).get("name")
#                 line_item["item_id"] = item_detail.get("ItemRef", {}).get("value")
#                 line_item["quantity"] = item_detail.get("Qty")
#                 line_item["unit_price"] = item_detail.get("UnitPrice")
#                 line_item["billable_status"] = item_detail.get("BillableStatus")
#                 line_item["customer_ref"] = item_detail.get("CustomerRef", {}).get(
#                     "name"
#                 )
#                 line_item["customer_id"] = item_detail.get("CustomerRef", {}).get(
#                     "value"
#                 )

#             standardized["line_items"].append(line_item)

#         return standardized


class BillableProjectViewSet(BaseModelViewSet):
    billing_type_amount_calculator = {
        "retainer": Coalesce(F("billing_amount"), F("client__retainer_amount")),
        "adhoc": Coalesce(
            F("billing_amount"),
            Sum(
                F("customer_orders__items__unit_cost")
                * F("customer_orders__items__delivered_quantity")
            ),
        ),
        "proposal": Coalesce(
            F("billing_amount"),
            Case(
                When(
                    Q(proposal__status=ProjectProposalStatusChoices.APPROVED),
                    then=F("proposal__est_price"),
                ),
                default=Decimal(0),
            ),
        ),
    }
    queryset = Project.objects.select_related("client", "proposal").annotate(
        computed_billing_type=Coalesce(F("billing_type"), F("client__billing_type")),
        computed_billing_amount=Case(
            When(
                computed_billing_type="retainer",
                then=billing_type_amount_calculator["retainer"],
            ),
            When(
                computed_billing_type="adhoc",
                then=billing_type_amount_calculator["adhoc"],
            ),
            When(
                computed_billing_type="proposal",
                then=billing_type_amount_calculator["proposal"],
            ),
        ),
    )
    filterset_class = ProjectFilterSet
    serializer_class = BillableProjectSerializer
    http_method_names = ["get"]


class PayableBillViewSet(BaseModelViewSet):
    queryset = PayableBill.objects.all()
    serializer_class = PayableBillSerializer
    filterset_class = PayableBillFilterSet


class InvoiceViewSet(BaseModelViewSet):
    queryset = Invoice.objects.all()
    action_serializers = {"get_project_co_items": BillableOrderItemSerializer}
    serializer_class = InvoiceSerializer

    @extend_schema(
        parameters=[
            OpenApiParameter(
                name="project",
                description="Project ID to fetch billable order items",
                required=True,
                type=OpenApiTypes.INT,
                location=OpenApiParameter.QUERY,
            )
        ],
    )
    @decorators.action(
        methods=["get"],
        url_path="billable-order-items",
        detail=False,
        pagination_class=None,
    )
    def get_project_co_items(self, request, *args, **kwargs):
        project_id = request.query_params.get("project")
        if not project_id:
            raise ValidationError("'project' missing in query params")
        qs = (
            OrderItem.objects.select_related("product", "product__parent")
            .prefetch_related(
                Prefetch(
                    "purchase_order_items",
                    queryset=PurchaseOrderItem.objects.filter(
                        order__vendor__vendor_type=VendorTypeChoices.PRODUCT
                    ),
                )
            )
            .filter(order__project=project_id)
            .order_by("id")
        )
        serializer = self.get_serializer(qs, many=True)

        grouped_products = {}
        for item in serializer.data:
            variant_product = item.get("product") or {}
            parent_product = variant_product.get("parent") or variant_product

            product_id = parent_product.get("id")
            if product_id not in grouped_products:
                grouped_products[product_id] = {
                    "product": {
                        "id": parent_product.get("id"),
                        "name": parent_product.get("name"),
                    },
                    "variants": {},
                }

            variants = grouped_products[product_id]["variants"]
            variant_id = variant_product.get("id")
            if variant_id not in variants:
                variants[variant_id] = {
                    "id": variant_product.get("id"),
                    "name": variant_product.get("name"),
                    "order_items": [],
                }

            order_item_payload = dict(item)
            order_item_payload.pop("product", None)
            variants[variant_id]["order_items"].append(order_item_payload)

        response_data = []
        for product_group in grouped_products.values():
            variant_list = []
            for variant_group in product_group["variants"].values():
                variant_list.append(
                    {
                        "id": variant_group["id"],
                        "name": variant_group["name"],
                        "order_items": variant_group["order_items"],
                    }
                )

            response_data.append(
                {
                    "product": product_group["product"],
                    "variants": variant_list,
                }
            )

        return response.Response(response_data)

    @decorators.action(
        methods=["post"],
        detail=True,
        url_path="approve",
        url_name="approve",
    )
    def approve(self, request, pk=None):
        """Approve a draft bill."""
        invoice: Invoice = self.get_object()
        if invoice.status != BillStatusChoices.DRAFT:
            raise ValidationError("Only draft bills can be approved")
        if invoice.total_amount <= 0:
            raise ValidationError(
                "Cannot approve bill with zero or negative total amount"
            )
        if not invoice.billing_address:
            raise ValidationError("Bill must have billing address to be approved")

        qb_client = get_qbo_client()
        if not qb_client:
            return response.Response(
                {"url": get_authorization_url(), "message": "QBO Authorization Needed"},
                status=status.HTTP_307_TEMPORARY_REDIRECT,
            )

        try:
            qbo_invoice = create_qbo_invoice(
                qb_client=qb_client, invoice_instance=invoice
            )
            invoice.qbo_id = qbo_invoice.Id
            invoice.status = BillStatusChoices.APPROVED
            invoice.save()

        except QuickbooksException as exc:
            raise ValidationError(f"QuickBooks sync failed: {str(exc)}")
        except Exception:
            raise
        return response.Response(
            {"message": "Invoice approved and saved in quickbooks"},
            status=status.HTTP_200_OK,
        )

    @decorators.action(
        methods=["post"],
        detail=True,
        url_path="send-to-client",
        url_name="send_to_client",
    )
    def save_on_qbo(self, request, pk):
        invoice: Invoice = self.get_object()
        if not invoice.status == BillStatusChoices.APPROVED or not invoice.approved_at:
            raise ValidationError("Please approve the invoice")

        qb_client = get_qbo_client()

        if not qb_client:
            return response.Response(
                {"url": get_authorization_url()},
                status=status.HTTP_307_TEMPORARY_REDIRECT,
            )

        try:
            qbo_invoice = get_qbo_invoice(
                qb_client=qb_client, qbo_invoice_id=invoice.qbo_id
            )
            qbo_invoice.send(qb=qb_client)
            invoice.status = BillStatusChoices.SENT
            invoice.save()

        except QuickbooksException as exc:
            raise ValidationError(f"QuickBooks sync failed: {str(exc)}")

        return response.Response(
            {
                "message": "Invoice sent to client",
            },
            status=status.HTTP_200_OK,
        )

    @decorators.action(methods=["get"], detail=False, url_path="billable-projects")
    def get_billable_projects(self, request, *args, **kwargs):
        queryset = Project.objects.select_related(
            "client",
        ).filter(
            ~Q(client__billing_type="")
            | Q(status=ProjectStatusChoices.BILLABLE)
            | Q(status=ProjectStatusChoices.BILLED)
            | Q(status=ProjectStatusChoices.PAID)
        )
