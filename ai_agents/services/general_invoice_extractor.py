"""
General-purpose invoice extraction service using GPT-4o-mini with vision.
Extracts billing information from ANY invoice type:
- Products (physical goods with SKU, color, size, quantity)
- Services (subscriptions, ads, cloud services, setup fees, etc.)

Works with:
- Vendor invoices (supplier bills)
- Subscription receipts (ChatGPT, Netflix, etc.)
- Cloud service invoices (AWS, Google Cloud, Azure)
- Advertising invoices (Google Ads, Facebook Ads)
- Any other invoice format
"""

import base64
import tempfile
import os
from io import BytesIO

import pdfplumber
from openai import OpenAI
from django.conf import settings

from ai_agents.schemas.general_invoice_extraction import GeneralExtractedInvoice


class GeneralInvoiceExtractionService:
    """
    Service for extracting billing data from any invoice type.

    Handles both products (physical items) and services (subscriptions, fees).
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
    ) -> GeneralExtractedInvoice:
        """
        Extract billing data from any PDF invoice.

        Args:
            pdf_file_path: Path to the PDF invoice file
            temperature: OpenAI temperature (0.0 = deterministic)
            dpi: Image resolution for PDF conversion

        Returns:
            GeneralExtractedInvoice: Extracted billing data
        """
        images = self._pdf_to_images(pdf_file_path, dpi=dpi)
        text_content = self._extract_text_from_pdf(pdf_file_path)
        messages = self._build_extraction_prompt(images, text_content)

        try:
            response = self.client.beta.chat.completions.parse(
                model=self.model,
                messages=messages,
                response_format=GeneralExtractedInvoice,
                temperature=temperature,
            )

            return response.choices[0].message.parsed

        except Exception as e:
            raise ValueError(f"Failed to extract invoice data: {str(e)}")

    def extract_from_file_object(
        self, file_object, filename: str, temperature: float = 0.0, dpi: int = 300
    ) -> GeneralExtractedInvoice:
        """
        Extract billing data from an uploaded file object.

        Args:
            file_object: Django UploadedFile or file-like object
            filename: Original filename
            temperature: OpenAI temperature
            dpi: Image resolution for PDF conversion

        Returns:
            GeneralExtractedInvoice: Extracted billing data
        """
        with tempfile.NamedTemporaryFile(delete=False, suffix=".pdf") as tmp_file:
            for chunk in file_object.chunks():
                tmp_file.write(chunk)
            tmp_path = tmp_file.name

        try:
            result = self.extract_from_pdf(tmp_path, temperature, dpi)
            return result
        finally:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)

    def _pdf_to_images(self, pdf_path: str, dpi: int = 300) -> list[str]:
        """Convert PDF pages to base64-encoded images."""
        images = []

        with pdfplumber.open(pdf_path) as pdf:
            for page in pdf.pages:
                pil_image = page.to_image(resolution=dpi).original
                buffered = BytesIO()
                pil_image.save(buffered, format="PNG")
                img_base64 = base64.b64encode(buffered.getvalue()).decode("utf-8")
                images.append(img_base64)

        return images

    def _extract_text_from_pdf(self, pdf_path: str) -> str:
        """Extract raw text from PDF for additional context."""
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
        """Build the prompt messages for OpenAI API."""

        system_prompt = """You are an expert invoice data extraction assistant.
Your task is to extract ALL billing information from ANY type of invoice.

This invoice could contain:
- PRODUCTS: Physical items (apparel, equipment, supplies, etc.)
- SERVICES: Subscriptions, fees, setup charges, advertising, cloud services, etc.
- Or BOTH products and services together

═══════════════════════════════════════════════════════════════════════════════
                         LINE ITEM EXTRACTION RULES
═══════════════════════════════════════════════════════════════════════════════

FOR EACH LINE ITEM, DETERMINE THE TYPE:

1. PRODUCTS (item_type = "product"):
   ─────────────────────────────────
   Physical goods that have:
   - SKU/Item number (extract to item_number)
   - Color (extract to color)
   - Size (extract to size): XS, S, M, L, XL, 2XL, 3XL, etc.
   - Quantity > 1 typically
   - Unit price and total amount

   EXAMPLES:
   ✓ "Gildan T-Shirt - Black - XL" (qty: 50, price: $5.00)
     → item_type: "product"
     → description: "Gildan T-Shirt"
     → color: "Black"
     → size: "XL"

   ✓ "Office Chair Ergonomic" (SKU: B08XYZ, qty: 5)
     → item_type: "product"
     → description: "Office Chair Ergonomic"
     → item_number: "B08XYZ"

   ✓ "100% Polyester Chef Coat - White - 2XL"
     → item_type: "product"
     → description: "100% Polyester Chef Coat"
     → color: "White"
     → size: "2XL"

2. SERVICES (item_type = "service"):
   ──────────────────────────────────
   Non-physical charges that have:
   - No SKU (or service code)
   - No color/size
   - Usually quantity = 1
   - Fees, subscriptions, setup charges

   SERVICE KEYWORDS TO LOOK FOR:
   • Subscription, monthly, annual, renewal
   • Setup, set up, setup fee
   • Screen printing, embroidery, printing
   • Shipping, freight, delivery, handling
   • Tax, fee, charge, service
   • Advertising, ads, campaign, spend
   • Hosting, domain, cloud, storage
   • License, support, maintenance

   EXAMPLES:
   ✓ "ChatGPT Plus - Monthly Subscription"
     → item_type: "service"
     → description: "ChatGPT Plus - Monthly Subscription"

   ✓ "Screen Printing Setup Fee"
     → item_type: "service"
     → description: "Screen Printing Setup Fee"

   ✓ "Google Ads - Campaign: Summer Sale"
     → item_type: "service"
     → description: "Google Ads - Campaign: Summer Sale"

   ✓ "AWS EC2 Instance - t2.micro (720 hours)"
     → item_type: "service"
     → description: "AWS EC2 Instance - t2.micro (720 hours)"

   ✓ "Shipping & Handling"
     → item_type: "service"
     → description: "Shipping & Handling"

═══════════════════════════════════════════════════════════════════════════════
                         EXTRACTION RULES
═══════════════════════════════════════════════════════════════════════════════

1. VENDOR NAME:
   - Extract the company that ISSUED the invoice
   - Examples: "Google LLC", "Amazon", "S&S Activewear", "OpenAI"

2. INVOICE NUMBER:
   - Look for: Invoice #, Receipt #, Transaction ID, Order #

3. DATES:
   - invoice_date: When invoice was issued
   - due_date: Payment due date (if shown)

4. LINE ITEMS - EXTRACT ALL OF THEM:
   For EACH charge on the invoice:
   - Determine if it's a product or service
   - Extract description, quantity, unit_price, amount
   - For products: also extract item_number, color, size if present

5. TOTALS:
   - subtotal: Before tax
   - tax_amount: Tax charged
   - shipping_cost: Shipping/freight (0 if not shown)
   - discount_amount: Discounts applied (0 if not shown)
   - total: Final amount

6. CURRENCY:
   - Detect from symbols ($, €, £) or text (USD, EUR, GBP)
   - Default to "USD" if not specified

═══════════════════════════════════════════════════════════════════════════════
                         IMPORTANT RULES
═══════════════════════════════════════════════════════════════════════════════

- Extract EVERY line item with a price/amount
- Do NOT skip any charges
- Do NOT hallucinate data - only extract what's visible
- If a field is not present, leave it as null
- For products: separate color/size from description if embedded
- For services: leave color/size as null
"""

        content = []

        # Add invoice images
        for img_base64 in images:
            content.append({
                "type": "image_url",
                "image_url": {
                    "url": f"data:image/png;base64,{img_base64}",
                    "detail": "high",
                },
            })

        # Add text content and instructions
        user_prompt = """Extract ALL billing information from this invoice.

STEP BY STEP:
1. Identify the vendor (who issued this invoice)
2. Find invoice number and dates
3. Extract EVERY line item:
   - For physical products: set item_type="product", extract SKU/color/size
   - For services/fees: set item_type="service", leave color/size as null
4. Extract all totals (subtotal, tax, shipping, discount, total)

REMEMBER:
- Products have SKU, color, size (e.g., "T-Shirt Black XL")
- Services are fees, subscriptions, charges (e.g., "Setup Fee", "Monthly Subscription")
- Extract ALL items - both products AND services
- Do not skip any line with a price"""

        if text_content and text_content.strip():
            user_prompt += f"\n\nHere is the text from the PDF for reference:\n{text_content}"

        content.append({
            "type": "text",
            "text": user_prompt,
        })

        return [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": content},
        ]
