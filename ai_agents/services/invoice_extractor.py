"""
AI-powered invoice extraction service using GPT-4o-mini with vision.
Extracts structured data from invoice PDFs with high accuracy.
"""

import base64
import json
from io import BytesIO
from typing import Optional
from decimal import Decimal

import pdfplumber
from PIL import Image
from openai import OpenAI
from django.conf import settings

from ai_agents.schemas.invoice_extraction import ExtractedInvoiceData


class InvoiceExtractionService:
    """
    Service for extracting structured data from invoice PDFs using AI.

    Uses GPT-4o-mini with vision for cost-effective and accurate extraction.
    Handles various invoice formats and layouts.
    """

    def __init__(self):
        """Initialize the service with OpenAI client."""
        api_key = getattr(settings, "OPENAI_API_KEY", None)
        if not api_key:
            raise ValueError(
                "OPENAI_API_KEY not configured. "
                "Add it to your .env file: OPENAI_API_KEY='sk-...'"
            )
        self.client = OpenAI(api_key=api_key)
        self.model = "gpt-4o-mini"

    def extract_from_pdf(
        self, pdf_file_path: str, temperature: float = 0.0, dpi: int = 300
    ) -> ExtractedInvoiceData:
        """
        Extract structured invoice data from a PDF file.

        Args:
            pdf_file_path: Path to the PDF invoice file
            temperature: OpenAI temperature (0.0 = deterministic, best for data extraction)
            dpi: Image resolution for PDF conversion (300 DPI recommended for accuracy)

        Returns:
            ExtractedInvoiceData: Structured invoice data

        Raises:
            ValueError: If extraction fails or API key is missing
            FileNotFoundError: If PDF file doesn't exist
        """
        # Convert PDF pages to images
        images = self._pdf_to_images(pdf_file_path, dpi=dpi)

        # Extract text from PDF for context
        text_content = self._extract_text_from_pdf(pdf_file_path)

        # Prepare messages for OpenAI API
        messages = self._build_extraction_prompt(images, text_content)

        try:
            # Call OpenAI API with structured output
            response = self.client.beta.chat.completions.parse(
                model=self.model,
                messages=messages,
                response_format=ExtractedInvoiceData,
                temperature=temperature,
            )

            # Parse the structured response
            extracted_data = response.choices[0].message.parsed

            return extracted_data

        except Exception as e:
            raise ValueError(f"Failed to extract invoice data: {str(e)}")

    def _pdf_to_images(self, pdf_path: str, dpi: int = 300) -> list[str]:
        """
        Convert PDF pages to base64-encoded images.

        Args:
            pdf_path: Path to PDF file
            dpi: DPI for image conversion (300 recommended for accuracy, 150 for cost savings)

        Returns:
            List of base64-encoded PNG images
        """
        images = []

        with pdfplumber.open(pdf_path) as pdf:
            for page in pdf.pages:
                # Convert page to PIL Image
                pil_image = page.to_image(resolution=dpi).original

                # Convert to base64
                buffered = BytesIO()
                pil_image.save(buffered, format="PNG")
                img_base64 = base64.b64encode(buffered.getvalue()).decode("utf-8")

                images.append(img_base64)

        return images

    def _extract_text_from_pdf(self, pdf_path: str) -> str:
        """
        Extract raw text from PDF for additional context.

        Args:
            pdf_path: Path to PDF file

        Returns:
            Extracted text content
        """
        text_parts = []

        with pdfplumber.open(pdf_path) as pdf:
            for page in pdf.pages:
                text = page.extract_text()
                if text:
                    text_parts.append(text)

        return "\n\n".join(text_parts)

    def _build_extraction_prompt(
        self, images: list[str], text_content: str
    ) -> list[dict]:
        """
        Build the prompt messages for OpenAI API.

        Args:
            images: List of base64-encoded images
            text_content: Extracted text from PDF

        Returns:
            List of message dictionaries for OpenAI API
        """
        system_prompt = """You are an expert invoice data extraction assistant with exceptional attention to detail.
Your task is to extract ALL information from invoice PDFs with 100% accuracy by carefully reading EVERY character.

CRITICAL REQUIREMENTS:
1. Extract EVERY piece of information visible on the invoice
2. Do NOT hallucinate or make up data
3. If a field is not present, leave it as null/empty EXCEPT:
   - currency: use "USD" if not specified
   - tax_amount: use "0.00" if not shown
   - shipping_cost: use "0.00" if not shown
   - discount_amount: use "0.00" if not shown
   - amount_paid: use "0.00" if not shown

4. LINE ITEMS - READ TABLES VERY CAREFULLY:
   - Look for separate columns for: Description, Color, Size, Quantity, Price, Total
   - If Color and Size are in separate columns, extract them separately
   - Some invoices may have "Colors/Stitches" and "Size" columns - read these carefully
   - Each line item must include its specific color and size if shown
   - Do NOT combine multiple sizes into one line item
   - Each row in the table is a separate line item

5. FINANCIAL TOTALS - VERIFY CAREFULLY:
   - Read ALL digits in monetary amounts (e.g., $961.68 not $96.68)
   - Double-check that subtotal + tax + shipping = total
   - Verify balance_due = total - amount_paid
   - Look carefully at decimal places and commas

6. PURCHASE ORDER vs VENDOR ORDER - CRITICAL DISTINCTION:
   There are TWO different reference numbers - do NOT confuse them:

   A) po_number (Customer's PO) - MOST IMPORTANT FOR MATCHING:
      - Look for fields labeled: "PO:", "PO#", "P.O.", "Purchase Order:", "Customer PO:"
      - This is the CUSTOMER'S internal reference number
      - Example: "PO: 3897" or "PO: 3897 Staks Hoodies" → extract "3897"
      - Also check "Ship To" attention lines like "Attn: LFB PO 3897" → extract "3897"
      - Extract ONLY the numeric part (ignore text descriptions after the number)
      - This is ESSENTIAL for matching the invoice to our system

   B) order_number (Vendor's Order) - SEPARATE field:
      - Look for fields labeled: "Order:", "Order#", "Order Number:", "Vendor Order:"
      - This is the VENDOR'S internal order reference
      - Example: "Order: 68781507" → extract "68781507"
      - This is NOT the same as the customer's PO number

   C) tracking_number:
      - Look for: "Tracking:", "Tracking#", "Shipment Tracking:"
      - This is the shipping carrier's tracking number

7. OTHER IMPORTANT DATA:
   - Vendor information (name, address, contact details)
   - Customer billing and shipping addresses
   - Invoice numbers, dates, and reference numbers
   - Extract addresses in full detail (street, city, state, zip, country)

8. ACCURACY:
   - Zoom in mentally to read small text
   - Verify all numbers are correct (check decimal places)
   - Preserve exact values - do not round or approximate

IMPORTANT FORMATTING:
- For dates, use the format seen on the invoice (MM/DD/YYYY format preferred)
- For monetary values, include cents (e.g., 55.00 not 55)
- For tax_rate: extract as a decimal number (e.g., "0.0" for 0%, "5.5" for 5.5%) - DO NOT include the % symbol
- Read the ENTIRE number including all digits before and after decimal point
"""

        # Build message content with images
        content = []

        # Add all invoice page images
        for img_base64 in images:
            content.append({
                "type": "image_url",
                "image_url": {
                    "url": f"data:image/png;base64,{img_base64}",
                    "detail": "high",  # High detail for accurate extraction
                },
            })

        # Add extracted text as additional context
        if text_content and text_content.strip():
            content.append({
                "type": "text",
                "text": f"""Extract structured data from this invoice.

Here is the text content extracted from the PDF for reference:
{text_content}

Now extract ALL fields into the structured format. Be thorough and accurate.
Pay special attention to reading the table columns for Color and Size.
Verify all monetary amounts are complete (don't miss digits).""",
            })
        else:
            # No text extracted - rely fully on vision
            content.append({
                "type": "text",
                "text": """Extract structured data from this invoice image.

IMPORTANT: This invoice uses special fonts/formatting, so carefully read EVERY detail from the image:
- Look for table columns labeled "Color", "Colors/Stitches", or similar
- Look for table columns labeled "Size"
- Read each row in the line items table as a separate item with its own color and size
- Read ALL digits in monetary amounts carefully (e.g., check if it's $961.68 not $96.68)
- Verify the totals at the bottom of the invoice match the line item sums

Extract ALL fields into the structured format with maximum accuracy.""",
            })

        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": content},
        ]

        return messages

    def extract_from_file_object(
        self, file_object, filename: str, temperature: float = 0.0, dpi: int = 300
    ) -> ExtractedInvoiceData:
        """
        Extract structured invoice data from an uploaded file object.

        Args:
            file_object: Django UploadedFile or file-like object
            filename: Original filename
            temperature: OpenAI temperature
            dpi: Image resolution for PDF conversion (300 recommended)

        Returns:
            ExtractedInvoiceData: Structured invoice data
        """
        # Save temporarily to process with pdfplumber
        import tempfile
        import os

        with tempfile.NamedTemporaryFile(
            delete=False, suffix=".pdf"
        ) as tmp_file:
            # Write uploaded file to temp location
            for chunk in file_object.chunks():
                tmp_file.write(chunk)
            tmp_path = tmp_file.name

        try:
            result = self.extract_from_pdf(tmp_path, temperature, dpi)
            return result
        finally:
            # Clean up temp file
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)
