"""
AI-powered invoice extraction service using GPT-4o-mini with vision.
Extracts structured data from invoice PDFs and images with high accuracy.

Supports:
- PDF files (converted to images internally)
- Direct image uploads (PNG, JPG, JPEG, WebP, GIF, BMP)
"""

import base64
import json
import os
import tempfile
from io import BytesIO
from typing import Optional
from decimal import Decimal

import pdfplumber
from PIL import Image
from django.conf import settings

from ai_agents.observability.openai_client import get_openai_client
from ai_agents.observability.traceable import trace_llm_operation

from ai_agents.schemas.invoice_extraction import ExtractedInvoiceData


# Supported file extensions
SUPPORTED_PDF_EXTENSIONS = {".pdf"}
SUPPORTED_IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}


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
        self.client = get_openai_client()
        self.model = "gpt-4o-mini"

    @trace_llm_operation("extract_invoice_pdf", "invoice_extractor", default_provider="openai", default_model="gpt-4o-mini")
    def extract_from_pdf(
        self, pdf_file_path: str, temperature: float = 0.0, dpi: int = 400
    ) -> ExtractedInvoiceData:
        """
        Extract structured invoice data from a PDF file.

        Args:
            pdf_file_path: Path to the PDF invoice file
            temperature: OpenAI temperature (0.0 = deterministic, best for data extraction)
            dpi: Image resolution for PDF conversion (400 DPI recommended for accurate table reading)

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

    def _pdf_to_images(self, pdf_path: str, dpi: int = 400) -> list[str]:
        """
        Convert PDF pages to base64-encoded images.

        Args:
            pdf_path: Path to PDF file
            dpi: DPI for image conversion (400 recommended for table accuracy, 300 for general use)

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

4. VARIANT EXTRACTION (SIZE & COLOR) - CRITICAL FOR MATCHING:
   Product variants (size/color) can appear in TWO different ways - check BOTH:

   PATTERN A: Embedded in Product Description
   ─────────────────────────────────────────
   The size or color is part of the product name itself:

   EXAMPLES:
   ✓ "100% Polyester Ten Pearl Button Chef Coat - 2XL"
     → description: "100% Polyester Ten Pearl Button Chef Coat"
     → size: "2XL"

   ✓ "Comfort Colors 1466 Sweatshirt XL - Pepper"
     → description: "Comfort Colors 1466 Sweatshirt"
     → size: "XL"
     → color: "Pepper"

   ✓ "Gildan T-Shirt Medium Red"
     → description: "Gildan T-Shirt"
     → size: "Medium"
     → color: "Red"

   SIZE EXTRACTION RULES:
   • Look for size indicators at the END of description (after dash or space)
   • Common sizes: XS, S, M, L, XL, 2XL, 3XL, 4XL, 5XL, XXL, XXXL
   • Spelled out: Small, Medium, Large, X-Large, XX-Large
   • Numbers: 32, 34, 36 (for waist sizes), etc.
   • Extract size and remove it from description

   COLOR EXTRACTION RULES:
   • Look for color names at the END of description
   • Common colors: Black, White, Red, Blue, Navy, Gray, Pepper, etc.
   • Extract color and remove it from description

   PATTERN B: Separate Table Columns
   ──────────────────────────────────
   The invoice has dedicated columns for Size and Color:

   | Description               | Color  | Size | Qty | Rate | Amount |
   | Comfort Colors Sweatshirt | Pepper | M    | 68  | 2.76 | 187.68 |
   | Comfort Colors Sweatshirt | Pepper | XL   | 77  | 2.76 | 212.52 |

   → Extract color from "Color" or "Colors/Stitches" column
   → Extract size from "Size" column
   → Keep description as-is (don't duplicate color/size)

   WHEN TO USE WHICH PATTERN:
   • Check if the table has "Color" and "Size" columns → Use Pattern B
   • If no separate columns, look for variants in description → Use Pattern A
   • NEVER put the same variant in both places (avoid "Chef Coat - XL" with size="XL")

5. LINE ITEMS - READ THE TABLE STRUCTURE COLUMN BY COLUMN:
   *** CRITICAL: Look at the Rate AND Amount columns - if they are EMPTY/BLANK, skip that row ***

   STEP-BY-STEP PROCESS FOR EACH ROW:
   a) Read the Description column
   b) Read the Colors/Stitches column (if present)
   c) Read the Size column (if present)
   d) Read the Qty column
   e) CHECK THE "Rate" COLUMN → Is there a number/price? YES or NO?
   f) CHECK THE "Amount" COLUMN → Is there a number/total? YES or NO?

   IF Rate column AND Amount column BOTH have numbers → EXTRACT THIS ROW ✓
   IF Rate column OR Amount column is BLANK/EMPTY → SKIP THIS ROW ✗

   REAL EXAMPLES FROM TYPICAL INVOICES:

   ✓ EXTRACT - Row has ALL columns filled:
   | Description                  | Color  | Size | Qty | Rate   | Amount  |
   | Comfort Colors Sweatshirt 146| Pepper | M    | 68  | 2.76   | 187.68  | → EXTRACT
   | Comfort Colors Sweatshirt 146| Pepper | XL   | 77  | 2.76   | 212.52  | → EXTRACT
   | Ink: PUFF Ink set up         |        |      | 1   | 128.00 | 128.00  | → EXTRACT
   | Screen Fee                   |        |      | 2   | 12.50  | 25.00   | → EXTRACT

   ✗ SKIP - Row has Qty but NO Rate/Amount:
   | Description              | Color | Size | Qty | Rate | Amount |
   | Contract Printing_lla    |       |      | 293 |      |        | → SKIP (blank Rate and Amount)
   | Fleece print fee         |       |      | 293 |      |        | → SKIP (blank Rate and Amount)
   | Flash Charge             |       |      | 293 |      |        | → SKIP (blank Rate and Amount)
   | Underbase for dark       |       |      | 293 |      |        | → SKIP (blank Rate and Amount)

   IMPORTANT RULES:
   - Each SIZE is a separate line item (S, M, L, XL, 2XL, 3XL = 6 separate items)
   - Extract color from the "Colors/Stitches" column if present
   - Extract size from the "Size" column if present
   - If Rate or Amount columns are blank/empty, that row is NOT a billable item
   - Only rows with BOTH Qty AND Rate AND Amount are valid line items

6. VENDOR SERVICES - CRITICAL - MUST EXTRACT ALL SERVICES:
   ═══════════════════════════════════════════════════════════

   *** SERVICES ARE LINE ITEMS TOO - DO NOT SKIP THEM ***

   WHAT ARE VENDOR SERVICES?
   Services are charges for work performed, NOT physical products. They include:

   PRINTING SERVICES:
   - Screen printing fees
   - Embroidery charges
   - Digital printing
   - Heat press
   - Sublimation
   - Contract printing

   SETUP & PREPARATION CHARGES:
   - Ink setup / Ink set up
   - Screen setup / Screen fee
   - Digitizing fee / Digitizing charge
   - Setup fee / Set up charge
   - Art setup / Artwork setup
   - Color setup / Color charge
   - Puff ink setup / Flash setup
   - Underbase setup / Underbase charge

   ADDITIONAL SERVICES:
   - Receiving fee / Receiving charge
   - Counting fee / Counting charge
   - Tagging / Tag application
   - Folding / Bagging
   - Shipping / Freight
   - Rush fee / Rush charge
   - Sample fee

   HOW TO IDENTIFY SERVICES:
   ✓ Look for keywords: "setup", "fee", "charge", "printing", "embroidery", "ink"
   ✓ Usually has NO size or color (leave size=null, color=null)
   ✓ Description often includes work performed: "Screen Fee", "Ink: PUFF Ink set up"
   ✓ Has Qty (often 1 or number of colors/locations), Rate, and Amount filled

   EXTRACTION RULES FOR SERVICES:
   1. IF the row has Rate AND Amount → EXTRACT IT (product or service)
   2. Leave item_number, size, color as null for services
   3. Extract the full description exactly as shown
   4. Services are JUST AS IMPORTANT as products - do not skip them!

   EXAMPLES OF SERVICE LINE ITEMS TO EXTRACT:

   ✓ EXTRACT ALL OF THESE:
   | Description              | Color | Size | Qty | Rate   | Amount  |
   | Ink: PUFF Ink set up    |       |      | 1   | 128.00 | 128.00  | → SERVICE - EXTRACT
   | Screen Fee               |       |      | 2   | 12.50  | 25.00   | → SERVICE - EXTRACT
   | Embroidery Setup         |       |      | 1   | 50.00  | 50.00   | → SERVICE - EXTRACT
   | Receiving Charge         |       |      | 1   | 35.00  | 35.00   | → SERVICE - EXTRACT
   | Screen Printing          |       |      | 293 | 0.85   | 249.05  | → SERVICE - EXTRACT
   | Left Chest Embroidery    |       |      | 50  | 3.50   | 175.00  | → SERVICE - EXTRACT

   REMEMBER: Services help us bill the client for the full invoice amount!

7. FINANCIAL TOTALS - VERIFY CAREFULLY:
   - Read ALL digits in monetary amounts (e.g., $961.68 not $96.68)
   - Double-check that subtotal + tax + shipping = total
   - Verify balance_due = total - amount_paid
   - Look carefully at decimal places and commas

8. SKU/ITEM NUMBER EXTRACTION - CRITICAL FOR MATCHING:
   The item_number field is ESSENTIAL for accurate product matching!

   WHERE TO FIND SKU/ITEM NUMBER:
   ────────────────────────────────
   • Look for columns labeled: "Item #", "SKU", "Product Code", "Part #", "Item Number"
   • Check the beginning of the description for codes like "CC-1466-XL"
   • Look for alphanumeric codes: "1234-A", "SKU-789", "P-45678"

   EXTRACTION RULES:
   • Extract the EXACT SKU as it appears (preserve dashes, letters, numbers)
   • Examples:
     - "CC-1466-XL" → item_number: "CC-1466-XL"
     - "SKU: 12345" → item_number: "12345"
     - "1466 Comfort Colors Sweatshirt" → item_number: "1466"
   • If description starts with a code/number, extract it as item_number
   • This field is used to match products in the database, so accuracy is CRITICAL

9. PURCHASE ORDER vs VENDOR ORDER - CRITICAL DISTINCTION:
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

10. OTHER IMPORTANT DATA:
   - Vendor information (name, address, contact details)
   - Customer billing and shipping addresses
   - Invoice numbers, dates, and reference numbers
   - Extract addresses in full detail (street, city, state, zip, country)

11. ACCURACY:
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

CRITICAL LINE ITEM EXTRACTION PROCESS:
1. Scan the invoice table row by row
2. For EACH row, check these columns: Description | Color | Size | Qty | Rate | Amount
3. Look at the "Rate" column - does it have a number/price?
4. Look at the "Amount" column - does it have a number/total?
5. IF BOTH Rate AND Amount have values → EXTRACT this row as a line item (PRODUCT OR SERVICE)
6. IF Rate OR Amount is blank/empty → SKIP this row (it's just a note)

CRITICAL - EXTRACT BOTH PRODUCTS AND SERVICES:
- Products have sizes (S, M, L, XL) → EXTRACT
- Services (like "Screen Fee", "Ink Setup", "Embroidery") have NO size → EXTRACT
- Both are line items if they have Rate and Amount filled!

CRITICAL SKU AND VARIANT EXTRACTION:
- Check for Item #/SKU column and extract to item_number field
- If table has Size/Color columns, extract them to separate fields
- If Size/Color is embedded in description (e.g., "Chef Coat - 2XL"), extract and separate:
  * description: "Chef Coat"
  * size: "2XL"
- Look for sizes: XS, S, M, L, XL, 2XL, 3XL, XXL, Small, Medium, Large, etc.
- Look for colors: Black, White, Red, Blue, Navy, Pepper, Gray, etc.

Remember: If you see a row with Qty but blank Rate and Amount columns, DO NOT extract it.""",
            })
        else:
            # No text extracted - rely fully on vision
            content.append({
                "type": "text",
                "text": """Extract structured data from this invoice image.

CRITICAL LINE ITEM EXTRACTION - READ THE TABLE CAREFULLY:

Look at the invoice table. It likely has columns like:
[Description] [Color/Stitches] [Size] [Qty] [Rate] [Amount]

FOR EACH ROW IN THE TABLE:
1. Read the Qty column - note the quantity
2. READ THE "Rate" COLUMN → Does it have a price? (like 2.76, 128.00, 12.50)
3. READ THE "Amount" COLUMN → Does it have a total? (like 187.68, 128.00, 25.00)

DECISION RULE:
✓ IF Rate AND Amount BOTH have numbers → EXTRACT this row (PRODUCT OR SERVICE)
✗ IF Rate OR Amount is BLANK → SKIP this row

Common patterns you'll see:

PRODUCTS (have sizes):
- "Comfort Colors Sweatshirt" with Size: M, L, XL → EXTRACT each size
- Each size is a separate line with Qty, Rate, Amount → EXTRACT all

SERVICES (no size, but have Rate & Amount):
- "Ink: PUFF Ink set up" - Qty: 1, Rate: 128.00, Amount: 128.00 → EXTRACT
- "Screen Fee" - Qty: 2, Rate: 12.50, Amount: 25.00 → EXTRACT
- "Embroidery Setup" - Qty: 1, Rate: 50.00, Amount: 50.00 → EXTRACT
- "Receiving Charge" - Qty: 1, Rate: 35.00, Amount: 35.00 → EXTRACT

NON-BILLABLE (no Rate/Amount):
- "Contract Printing_lla" - Qty: 293, Rate: BLANK, Amount: BLANK → SKIP
- "Flash Charge" - Qty: 293, Rate: BLANK, Amount: BLANK → SKIP

Read the table structure visually - check if each cell has a value or is empty.
Only extract rows where Rate and Amount columns are filled in.

CRITICAL SKU AND VARIANT EXTRACTION:
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
1. SKU/Item Number:
   - Look for "Item #", "SKU", "Product Code" column
   - Extract to item_number field (e.g., "CC-1466-XL", "12345")
   - This is CRITICAL for product matching

2. Size and Color Variants:
   CHECK BOTH PATTERNS:

   Pattern A: Separate Columns
   If table has "Size" and "Color" columns → extract from there

   Pattern B: Embedded in Description
   If you see: "Chef Coat - 2XL" or "Sweatshirt XL Pepper"
   → Split it:
      description: "Chef Coat" or "Sweatshirt"
      size: "2XL" or "XL"
      color: "Pepper" (if present)

   Common sizes to look for: XS, S, M, L, XL, 2XL, 3XL, XXL, XXXL
   Common colors: Black, White, Red, Blue, Navy, Gray, Pepper, etc.""",
            })

        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": content},
        ]

        return messages

    @trace_llm_operation("extract_invoice_file", "invoice_extractor", default_provider="openai", default_model="gpt-4o-mini")
    def extract_from_file_object(
        self, file_object, filename: str, temperature: float = 0.0, dpi: int = 400
    ) -> ExtractedInvoiceData:
        """
        Extract structured invoice data from an uploaded file object (PDF or image).

        Automatically detects file type and routes to appropriate handler:
        - PDF files: converted to images via pdfplumber
        - Image files: processed directly without conversion

        Args:
            file_object: Django UploadedFile or file-like object
            filename: Original filename (used to detect file type)
            temperature: OpenAI temperature
            dpi: Image resolution for PDF conversion (400 recommended for table accuracy, only applies to PDFs)

        Returns:
            ExtractedInvoiceData: Structured invoice data
        """
        # Determine file type from extension
        file_ext = os.path.splitext(filename.lower())[1]

        if file_ext in SUPPORTED_PDF_EXTENSIONS:
            # PDF file - save temporarily and process with pdfplumber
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

        elif file_ext in SUPPORTED_IMAGE_EXTENSIONS:
            # Image file - process directly without PDF conversion
            return self.extract_from_image(file_object, filename, temperature)

        else:
            raise ValueError(
                f"Unsupported file type: {file_ext}. "
                f"Supported types: PDF, PNG, JPG, JPEG, WebP, GIF, BMP"
            )

    def extract_from_image(
        self, file_object, filename: str, temperature: float = 0.0
    ) -> ExtractedInvoiceData:
        """
        Extract structured invoice data from an image file (PNG, JPG, etc.).

        Args:
            file_object: Django UploadedFile or file-like object
            filename: Original filename
            temperature: OpenAI temperature

        Returns:
            ExtractedInvoiceData: Structured invoice data
        """
        # Convert image to base64
        image_base64 = self._image_to_base64(file_object, filename)
        images = [image_base64]

        # No text extraction for images (only PDFs have embedded text)
        text_content = ""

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
            raise ValueError(f"Failed to extract invoice data from image: {str(e)}")

    def _image_to_base64(self, file_object, filename: str) -> str:
        """
        Convert an uploaded image file to base64-encoded PNG.

        Args:
            file_object: Django UploadedFile or file-like object
            filename: Original filename (for format detection)

        Returns:
            Base64-encoded PNG string
        """
        # Read the image data
        if hasattr(file_object, 'chunks'):
            # Django UploadedFile - read all chunks
            image_data = b''.join(chunk for chunk in file_object.chunks())
        else:
            # Regular file-like object
            image_data = file_object.read()

        # Open with PIL and convert to PNG (for consistent format)
        pil_image = Image.open(BytesIO(image_data))

        # Convert to RGB if necessary (handles RGBA, P mode, etc.)
        if pil_image.mode in ('RGBA', 'P', 'LA'):
            # Create white background for transparency
            background = Image.new('RGB', pil_image.size, (255, 255, 255))
            if pil_image.mode == 'P':
                pil_image = pil_image.convert('RGBA')
            background.paste(pil_image, mask=pil_image.split()[-1] if pil_image.mode == 'RGBA' else None)
            pil_image = background
        elif pil_image.mode != 'RGB':
            pil_image = pil_image.convert('RGB')

        # Convert to base64 PNG
        buffered = BytesIO()
        pil_image.save(buffered, format="PNG")
        img_base64 = base64.b64encode(buffered.getvalue()).decode("utf-8")

        return img_base64
