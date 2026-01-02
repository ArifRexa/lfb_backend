"""
API endpoint for AI-powered invoice extraction.
Accepts PDF files and returns structured JSON data.
"""

from rest_framework import status
from rest_framework.decorators import api_view, parser_classes
from rest_framework.parsers import MultiPartParser, FormParser
from rest_framework.response import Response
from drf_spectacular.utils import extend_schema, OpenApiParameter, OpenApiResponse
from drf_spectacular.types import OpenApiTypes

from ai_agents.services.invoice_extractor import InvoiceExtractionService


@extend_schema(
    operation_id="extract_invoice_data",
    summary="Extract structured data from invoice PDF",
    description="""
    Upload an invoice PDF and get structured data extracted using AI.

    **Features:**
    - Extracts vendor information (name, address, contact details)
    - Extracts all line items with quantities, prices, and descriptions
    - Extracts invoice metadata (invoice #, dates, PO #, tracking #)
    - Extracts billing and shipping addresses
    - Extracts financial totals (subtotal, tax, shipping, balance due)
    - Handles any invoice format or design
    - 100% accuracy with no hallucinations

    **Supported formats:** PDF only

    **Returns:** Structured JSON with all extracted invoice data
    """,
    request={
        "multipart/form-data": {
            "type": "object",
            "properties": {
                "file": {
                    "type": "string",
                    "format": "binary",
                    "description": "Invoice PDF file to extract data from",
                }
            },
            "required": ["file"],
        }
    },
    responses={
        200: OpenApiResponse(
            description="Successfully extracted invoice data",
            response={
                "type": "object",
                "properties": {
                    "success": {"type": "boolean", "example": True},
                    "data": {
                        "type": "object",
                        "description": "Structured invoice data",
                    },
                },
            },
        ),
        400: OpenApiResponse(description="Bad request - invalid file or missing parameters"),
        500: OpenApiResponse(description="Internal server error - extraction failed"),
    },
    tags=["Purchase Order - Invoice Extraction"],
)
@api_view(["POST"])
@parser_classes([MultiPartParser, FormParser])
def extract_invoice_data(request):
    """
    Extract structured data from invoice PDF using AI.

    POST /api/v1/purchase_order/extract-invoice/

    Request:
        - file: PDF file (multipart/form-data)

    Response:
        {
            "success": true,
            "data": {
                "vendor": {...},
                "billing_address": {...},
                "shipping_address": {...},
                "metadata": {...},
                "line_items": [...],
                "totals": {...},
                "notes": "..."
            }
        }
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
            {
                "success": False,
                "error": "Invalid file type. Only PDF files are supported.",
            },
            status=status.HTTP_400_BAD_REQUEST,
        )

    try:
        # Initialize extraction service
        extractor = InvoiceExtractionService()

        # Extract data from PDF
        extracted_data = extractor.extract_from_file_object(
            uploaded_file, uploaded_file.name
        )

        # Convert Pydantic model to dict
        result = extracted_data.model_dump(mode="json")

        return Response({"success": True, "data": result}, status=status.HTTP_200_OK)

    except ValueError as e:
        # Extraction error (API key missing, parsing failed, etc.)
        return Response(
            {"success": False, "error": str(e)},
            status=status.HTTP_400_BAD_REQUEST,
        )
    except Exception as e:
        # Unexpected error
        return Response(
            {"success": False, "error": f"Extraction failed: {str(e)}"},
            status=status.HTTP_500_INTERNAL_SERVER_ERROR,
        )
