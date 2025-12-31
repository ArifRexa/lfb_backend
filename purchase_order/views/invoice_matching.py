"""
API endpoints for Invoice-to-PO matching.
Returns form-compatible response for frontend ReceiveShipmentForm.
"""

from rest_framework import status
from rest_framework.decorators import api_view, parser_classes
from rest_framework.parsers import MultiPartParser, FormParser, JSONParser
from rest_framework.response import Response
from drf_spectacular.utils import extend_schema, OpenApiResponse

from purchase_order.services.invoice_matching import InvoiceMatchingService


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
        400: OpenApiResponse(description="Bad request - invalid file or PO not found"),
        500: OpenApiResponse(description="Internal server error"),
    },
    tags=["Purchase Order - Invoice Matching"],
)
@api_view(["POST"])
@parser_classes([MultiPartParser, FormParser])
def extract_and_match_invoice(request):
    """
    Extract invoice data from PDF and match to a Purchase Order.
    Returns form-compatible response.
    """
    # Validate file is present
    if "file" not in request.FILES:
        return Response(
            {"success": False, "error": "No file provided. Please upload a PDF file."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    uploaded_file = request.FILES["file"]

    # Validate file type
    if not uploaded_file.name.lower().endswith(".pdf"):
        return Response(
            {"success": False, "error": "Invalid file type. Only PDF files are supported."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    try:
        service = InvoiceMatchingService()
        report = service.extract_and_match(uploaded_file, uploaded_file.name)

        return Response(
            report.model_dump(mode="json"),
            status=status.HTTP_200_OK if report.success else status.HTTP_400_BAD_REQUEST,
        )

    except Exception as e:
        return Response(
            {"success": False, "error": f"Matching failed: {str(e)}"},
            status=status.HTTP_500_INTERNAL_SERVER_ERROR,
        )


@extend_schema(
    operation_id="confirm_invoice_receipt",
    summary="Confirm matched items and update received quantities",
    description="""
    After reviewing the matching report, use this endpoint to confirm receipt.

    **Actions performed:**
    1. Update received_quantity for each confirmed OrderItem
    2. Create StockMovement records for inventory tracking
    3. Check if Purchase Order is fully received
    """,
    request={
        "application/json": {
            "type": "object",
            "properties": {
                "purchase_order_id": {"type": "integer"},
                "invoice_number": {"type": "string"},
                "items_to_receive": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "order_item_id": {"type": "integer"},
                            "quantity": {"type": "integer"},
                        },
                        "required": ["order_item_id", "quantity"],
                    },
                },
                "staff_id": {"type": "integer"},
                "notes": {"type": "string"},
            },
            "required": ["purchase_order_id", "invoice_number", "items_to_receive"],
        }
    },
    responses={
        200: OpenApiResponse(description="Successfully confirmed receipt"),
        400: OpenApiResponse(description="Bad request - invalid data"),
        404: OpenApiResponse(description="Purchase Order not found"),
    },
    tags=["Purchase Order - Invoice Matching"],
)
@api_view(["POST"])
@parser_classes([JSONParser])
def confirm_invoice_receipt(request):
    """Confirm receipt of matched items and update received quantities."""
    data = request.data

    required_fields = ["purchase_order_id", "invoice_number", "items_to_receive"]
    missing_fields = [f for f in required_fields if f not in data]
    if missing_fields:
        return Response(
            {"success": False, "error": f"Missing required fields: {missing_fields}"},
            status=status.HTTP_400_BAD_REQUEST,
        )

    try:
        service = InvoiceMatchingService()
        result = service.confirm_receipt(
            purchase_order_id=data["purchase_order_id"],
            invoice_number=data["invoice_number"],
            items_to_receive=data["items_to_receive"],
            staff_id=data.get("staff_id"),
            notes=data.get("notes"),
        )

        status_code = status.HTTP_200_OK if result.success else status.HTTP_400_BAD_REQUEST
        return Response(result.model_dump(), status=status_code)

    except Exception as e:
        return Response(
            {"success": False, "error": f"Confirmation failed: {str(e)}"},
            status=status.HTTP_500_INTERNAL_SERVER_ERROR,
        )
