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

Supports:
- PDF files (converted to images internally)
- Direct image uploads (PNG, JPG, JPEG, WebP, GIF, BMP)
"""

import base64
import tempfile
import os
from io import BytesIO

import pdfplumber
from PIL import Image
from django.conf import settings

from ai_agents.observability.openai_client import get_openai_client
from ai_agents.observability.traceable import trace_llm_operation

from ai_agents.schemas.general_invoice_extraction import GeneralExtractedInvoice


# Supported file extensions
SUPPORTED_PDF_EXTENSIONS = {".pdf"}
SUPPORTED_IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}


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
        self.client = get_openai_client()
        self.model = "gpt-4o-mini"

    @trace_llm_operation("extract_general_invoice_pdf", "general_invoice_extractor", default_provider="openai", default_model="gpt-4o-mini")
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

    @trace_llm_operation("extract_general_invoice_file", "general_invoice_extractor", default_provider="openai", default_model="gpt-4o-mini")
    def extract_from_file_object(
        self, file_object, filename: str, temperature: float = 0.0, dpi: int = 300
    ) -> GeneralExtractedInvoice:
        """
        Extract billing data from an uploaded file object (PDF or image).

        Automatically detects file type and routes to appropriate handler:
        - PDF files: converted to images via pdfplumber
        - Image files: processed directly without conversion

        Args:
            file_object: Django UploadedFile or file-like object
            filename: Original filename (used to detect file type)
            temperature: OpenAI temperature
            dpi: Image resolution for PDF conversion (only applies to PDFs)

        Returns:
            GeneralExtractedInvoice: Extracted billing data
        """
        # Determine file type from extension
        file_ext = os.path.splitext(filename.lower())[1]

        if file_ext in SUPPORTED_PDF_EXTENSIONS:
            # PDF file - save temporarily and process with pdfplumber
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
    ) -> GeneralExtractedInvoice:
        """
        Extract billing data from an image file (PNG, JPG, etc.).

        Args:
            file_object: Django UploadedFile or file-like object
            filename: Original filename
            temperature: OpenAI temperature

        Returns:
            GeneralExtractedInvoice: Extracted billing data
        """
        # Convert image to base64
        image_base64 = self._image_to_base64(file_object, filename)
        images = [image_base64]

        # No text extraction for images (only PDFs have embedded text)
        text_content = ""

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

        system_prompt = """You are an expert invoice data extraction assistant with exceptional attention to detail.
Your task is to extract ALL billing information from ANY type of invoice with 100% accuracy.

═══════════════════════════════════════════════════════════════════════════════
                    CRITICAL: EXTRACT EACH LINE ITEM SEPARATELY
═══════════════════════════════════════════════════════════════════════════════

*** MOST IMPORTANT RULE: EACH ROW/LINE IN THE INVOICE = ONE SEPARATE LINE ITEM ***

NEVER combine multiple items into one. If you see 5 rows in a table, extract 5 line items.
If you see 10 charges listed, extract 10 line items.

EXAMPLE - CORRECT EXTRACTION:
Invoice shows:
| Description          | Qty | Price  | Amount |
| T-Shirt Black M      | 10  | $5.00  | $50.00 |
| T-Shirt Black L      | 15  | $5.00  | $75.00 |
| T-Shirt Black XL     | 20  | $5.00  | $100.00|
| Screen Setup Fee     | 1   | $25.00 | $25.00 |

✓ CORRECT: Extract 4 separate line items
✗ WRONG: Combine into 1 or 2 items

═══════════════════════════════════════════════════════════════════════════════
                         PRODUCT vs SERVICE DETECTION
═══════════════════════════════════════════════════════════════════════════════

STEP 1: Read each line/row carefully
STEP 2: Determine if it's a PRODUCT or SERVICE using these rules:

╔═══════════════════════════════════════════════════════════════════════════════╗
║  PRODUCTS (item_type = "product")                                             ║
║  ─────────────────────────────────                                            ║
║  Physical, tangible items you can touch/hold:                                 ║
║                                                                               ║
║  INDICATORS:                                                                  ║
║  • Has a physical name: shirt, mug, pen, hat, hoodie, jacket, bag, etc.      ║
║  • May have SKU/Item number                                                   ║
║  • May have color (Black, White, Red, Navy, etc.)                            ║
║  • May have size (S, M, L, XL, 2XL, etc.)                                    ║
║  • Usually quantity > 1                                                       ║
║  • Can be shipped/delivered physically                                        ║
║                                                                               ║
║  PRODUCT KEYWORDS:                                                            ║
║  shirt, tee, t-shirt, polo, hoodie, sweatshirt, jacket, coat, pants,         ║
║  shorts, hat, cap, beanie, bag, tote, mug, cup, bottle, pen, pencil,         ║
║  notebook, sticker, banner, sign, card, box, package, item, product,         ║
║  apparel, garment, merchandise, goods, material, supply, equipment           ║
║                                                                               ║
║  EXAMPLES:                                                                    ║
║  • "Gildan 5000 T-Shirt Black L" → PRODUCT                                   ║
║  • "Custom Printed Mug 11oz" → PRODUCT                                       ║
║  • "Promotional Pen Blue" → PRODUCT                                          ║
║  • "Comfort Colors 1566 Crunchberry M" → PRODUCT                             ║
║  • "Chef Coat White 2XL" → PRODUCT                                           ║
╚═══════════════════════════════════════════════════════════════════════════════╝

╔═══════════════════════════════════════════════════════════════════════════════╗
║  SERVICES (item_type = "service")                                             ║
║  ──────────────────────────────────                                           ║
║  Non-physical work, fees, subscriptions, or digital services:                 ║
║                                                                               ║
║  INDICATORS:                                                                  ║
║  • Describes work performed or fee charged                                    ║
║  • NO physical item name                                                      ║
║  • NO color/size (these should be null)                                       ║
║  • Usually quantity = 1                                                       ║
║  • Cannot be shipped physically                                               ║
║                                                                               ║
║  SERVICE KEYWORDS:                                                            ║
║  setup, set up, fee, charge, service, printing, print, screen,               ║
║  embroidery, digitizing, embroidering, decoration, labor, work,              ║
║  subscription, monthly, annual, yearly, renewal, plan, tier,                 ║
║  shipping, freight, delivery, handling, postage,                             ║
║  advertising, ads, campaign, marketing, promotion,                           ║
║  hosting, domain, cloud, storage, bandwidth, API, usage,                     ║
║  license, support, maintenance, consulting, design, artwork,                 ║
║  tax, discount, credit, adjustment, surcharge                                ║
║                                                                               ║
║  EXAMPLES:                                                                    ║
║  • "Screen Printing Setup" → SERVICE                                         ║
║  • "Embroidery Fee" → SERVICE                                                ║
║  • "ChatGPT Plus Subscription" → SERVICE                                     ║
║  • "Google Ads Campaign" → SERVICE                                           ║
║  • "AWS EC2 Usage" → SERVICE                                                 ║
║  • "Shipping & Handling" → SERVICE                                           ║
║  • "Rush Order Fee" → SERVICE                                                ║
║  • "Art Setup Charge" → SERVICE                                              ║
╚═══════════════════════════════════════════════════════════════════════════════╝

DECISION TREE:
1. Does it describe a physical item (shirt, mug, pen, etc.)? → PRODUCT
2. Does it describe work, fee, subscription, or digital? → SERVICE
3. Does it have color/size attributes? → Likely PRODUCT
4. Contains "fee", "setup", "charge", "subscription"? → SERVICE
5. Still unsure? → If it's tangible/shippable = PRODUCT, else = SERVICE

═══════════════════════════════════════════════════════════════════════════════
                         LINE ITEM EXTRACTION PROCESS
═══════════════════════════════════════════════════════════════════════════════

FOR EACH LINE/ROW IN THE INVOICE:

1. READ the description/item name
2. READ the quantity (default to 1 if not shown)
3. READ the unit price (price per item)
4. READ the amount/total (quantity × unit price)
5. DETERMINE if PRODUCT or SERVICE
6. For PRODUCTS: extract item_number, color, size if present
7. For SERVICES: leave item_number, color, size as null
8. CREATE a separate line_item entry

PARSING PRODUCT DESCRIPTIONS:
If description contains embedded color/size, split them:

"Gildan 5000 Heavy Cotton Tee - Black - Large"
→ description: "Gildan 5000 Heavy Cotton Tee"
→ color: "Black"
→ size: "Large"

"CC1566 Comfort Colors Sweatshirt Pepper XL"
→ description: "CC1566 Comfort Colors Sweatshirt"
→ item_number: "CC1566" (if it looks like a SKU)
→ color: "Pepper"
→ size: "XL"

═══════════════════════════════════════════════════════════════════════════════
                         OTHER EXTRACTION RULES
═══════════════════════════════════════════════════════════════════════════════

1. VENDOR NAME:
   - Extract the company that ISSUED the invoice (at the top/header)
   - Examples: "Google LLC", "Amazon", "S&S Activewear", "OpenAI", "SanMar"

2. INVOICE NUMBER:
   - Look for: Invoice #, Receipt #, Transaction ID, Order #, Ref #

3. DATES:
   - invoice_date: When invoice was issued (Invoice Date, Date, Issued)
   - due_date: Payment due date (Due Date, Payment Due, Due By)
   - Format as YYYY-MM-DD if possible

4. TOTALS:
   - subtotal: Sum before tax (Subtotal, Net Amount)
   - tax_amount: Tax charged (Tax, Sales Tax, VAT) - default "0.00"
   - shipping_cost: Shipping/freight - default "0.00"
   - discount_amount: Discounts - default "0.00"
   - total: Final amount (Total, Grand Total, Amount Due)

5. CURRENCY:
   - Detect from symbols ($, €, £) or text (USD, EUR, GBP)
   - Default to "USD" if not specified

═══════════════════════════════════════════════════════════════════════════════
                         ABSOLUTE RULES - DO NOT BREAK
═══════════════════════════════════════════════════════════════════════════════

1. NEVER combine multiple line items into one
2. NEVER skip any line item with a price/amount
3. NEVER hallucinate data - only extract what's visible
4. ALWAYS create separate entries for each row in the table
5. ALWAYS set item_type correctly (product or service)
6. For SERVICES: color and size MUST be null
7. For PRODUCTS: extract color/size if present, null if not
8. If unit_price is missing, calculate from amount/quantity
9. If amount is missing, calculate from unit_price × quantity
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
        user_prompt = """Extract ALL billing information from this invoice image.

═══════════════════════════════════════════════════════════════════════════════
                              EXTRACTION CHECKLIST
═══════════════════════════════════════════════════════════════════════════════

STEP 1: VENDOR & HEADER
□ Find vendor name (company that issued this invoice)
□ Find invoice number
□ Find invoice date and due date

STEP 2: LINE ITEMS - CRITICAL
*** COUNT THE ROWS IN THE TABLE/LIST ***
*** EACH ROW = ONE SEPARATE LINE ITEM ***

For EACH row/line:
□ Read description
□ Read quantity
□ Read unit price
□ Read amount/total
□ Determine: Is this a PRODUCT or SERVICE?
  - PRODUCT = physical item (shirt, mug, pen, hat, etc.)
  - SERVICE = fee, setup, subscription, shipping, printing, etc.
□ For PRODUCTS: extract color and size if shown
□ For SERVICES: set color and size to null

STEP 3: TOTALS
□ Extract subtotal
□ Extract tax amount (0.00 if not shown)
□ Extract shipping cost (0.00 if not shown)
□ Extract discount (0.00 if not shown)
□ Extract total

═══════════════════════════════════════════════════════════════════════════════
                              CRITICAL REMINDERS
═══════════════════════════════════════════════════════════════════════════════

✓ EACH table row = ONE line_item (NEVER combine!)
✓ Products = tangible items (clothes, mugs, pens, etc.)
✓ Services = fees, setup, printing, shipping, subscriptions
✓ For services: color=null, size=null
✓ For products: extract color/size from description if embedded
✓ Extract EVERY line with a price - don't skip any!

COUNT THE ITEMS: If you see 5 rows, you should have 5 line_items.
If you see 10 charges, you should have 10 line_items."""

        if text_content and text_content.strip():
            user_prompt += f"\n\n═══════════════════════════════════════════════════════════════════════════════\n                              TEXT FROM DOCUMENT\n═══════════════════════════════════════════════════════════════════════════════\n{text_content}"

        content.append({
            "type": "text",
            "text": user_prompt,
        })

        return [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": content},
        ]
