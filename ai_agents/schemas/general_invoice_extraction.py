"""
Pydantic schemas for general-purpose invoice extraction.
Used to extract billing information from ANY invoice type:
- Products (physical items with SKU, color, size)
- Services (subscriptions, ads, cloud services, etc.)
"""

from datetime import date
from decimal import Decimal
from enum import Enum
from typing import Optional
from pydantic import BaseModel, Field, field_validator, ConfigDict


class LineItemType(str, Enum):
    """Type of line item"""
    PRODUCT = "product"
    SERVICE = "service"


class GeneralLineItem(BaseModel):
    """
    Individual line item from any invoice - can be product or service.

    EACH ROW IN THE INVOICE TABLE = ONE GeneralLineItem.
    NEVER combine multiple rows into one item.
    """

    item_type: LineItemType = Field(
        description="""REQUIRED: Determine the type of this line item.

        'product' = Physical/tangible items that can be touched, shipped, or worn:
        - Apparel: shirts, hoodies, jackets, pants, hats, caps
        - Promotional: mugs, pens, bags, totes, bottles
        - Equipment: chairs, desks, electronics
        - Materials: paper, fabric, supplies
        - Any item with color/size attributes

        'service' = Non-physical work, fees, or digital services:
        - Setup fees: screen setup, art setup, digitizing
        - Printing services: screen printing, embroidery, heat press
        - Subscriptions: ChatGPT, Netflix, software licenses
        - Cloud services: AWS, Google Cloud, hosting
        - Shipping: freight, delivery, handling
        - Other fees: rush order, design, consulting

        RULE: If the item has a physical name (shirt, mug, pen) → 'product'
        RULE: If the item is a fee, service, or subscription → 'service'"""
    )
    description: str = Field(
        description="Product name or service description. For products with embedded color/size, extract them separately."
    )
    item_number: Optional[str] = Field(
        None,
        description="SKU, item number, or product code (e.g., 'B08XYZ', 'CC1566', 'G500'). Usually for products only."
    )
    color: Optional[str] = Field(
        None,
        description="Color of the product (e.g., 'Black', 'Navy', 'Red'). MUST be null for services."
    )
    size: Optional[str] = Field(
        None,
        description="Size of the product (e.g., 'S', 'M', 'L', 'XL', '2XL'). MUST be null for services."
    )
    quantity: int = Field(
        default=1,
        description="Quantity ordered. Products often have qty > 1, services usually have qty = 1."
    )
    unit_price: Decimal = Field(description="Price per unit before multiplying by quantity")
    amount: Decimal = Field(description="Total for this line (quantity × unit_price)")

    @field_validator("unit_price", "amount", mode="before")
    @classmethod
    def parse_decimal(cls, v):
        """Convert string currency to Decimal"""
        if v is None:
            return Decimal("0.00")
        if isinstance(v, str):
            # Remove currency symbols, commas, whitespace
            cleaned = v.replace("$", "").replace(",", "").replace("€", "").replace("£", "").strip()
            if not cleaned:
                return Decimal("0.00")
            return Decimal(cleaned)
        return v


class GeneralInvoiceTotals(BaseModel):
    """Invoice totals"""

    subtotal: Decimal = Field(description="Subtotal before tax")
    tax_amount: Decimal = Field(default=Decimal("0.00"), description="Tax amount")
    shipping_cost: Decimal = Field(default=Decimal("0.00"), description="Shipping/freight cost")
    discount_amount: Decimal = Field(default=Decimal("0.00"), description="Discount if any")
    total: Decimal = Field(description="Total amount")

    @field_validator("subtotal", "tax_amount", "shipping_cost", "discount_amount", "total", mode="before")
    @classmethod
    def parse_decimal(cls, v, info):
        """Convert string currency to Decimal"""
        if v is None:
            return Decimal("0.00")
        if isinstance(v, str):
            cleaned = v.replace("$", "").replace(",", "").replace("€", "").replace("£", "").strip()
            if not cleaned:
                return Decimal("0.00")
            return Decimal(cleaned)
        return v


class GeneralExtractedInvoice(BaseModel):
    """
    Complete extracted invoice data for general invoices (products + services).

    CRITICAL: Extract EACH line/row from the invoice as a SEPARATE item in line_items.
    If the invoice has 5 rows, line_items should have 5 entries.
    NEVER combine multiple rows into one entry.
    """

    vendor_name: str = Field(
        description="Name of the company that ISSUED this invoice (found at top/header)"
    )
    invoice_number: Optional[str] = Field(
        None,
        description="Invoice number, receipt number, or transaction ID"
    )
    invoice_date: Optional[date] = Field(
        None,
        description="Date the invoice was issued (format: YYYY-MM-DD)"
    )
    due_date: Optional[date] = Field(
        None,
        description="Payment due date (format: YYYY-MM-DD)"
    )
    currency: str = Field(
        default="USD",
        description="Currency code (USD, EUR, GBP, etc.)"
    )
    line_items: list[GeneralLineItem] = Field(
        description="""CRITICAL: List ALL products and services from the invoice.
        - EACH row in the invoice table = ONE entry in this list
        - NEVER combine multiple rows into one entry
        - If invoice has 5 rows, this list should have 5 items
        - Include both products AND services
        - Set item_type correctly for each: 'product' or 'service'"""
    )
    totals: GeneralInvoiceTotals = Field(description="Invoice totals (subtotal, tax, shipping, discount, total)")
    notes: Optional[str] = Field(None, description="Additional notes, payment instructions, or special terms")

    @field_validator("invoice_date", "due_date", mode="before")
    @classmethod
    def parse_date(cls, v):
        """Parse date from various formats"""
        if v is None:
            return None
        if isinstance(v, date):
            return v
        if isinstance(v, str):
            from datetime import datetime
            for fmt in ["%m/%d/%Y", "%Y-%m-%d", "%m-%d-%Y", "%d/%m/%Y", "%B %d, %Y", "%b %d, %Y"]:
                try:
                    return datetime.strptime(v, fmt).date()
                except ValueError:
                    continue
            return None
        return None

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "vendor_name": "Amazon Business",
                "invoice_number": "INV-2026-001234",
                "invoice_date": "2026-01-01",
                "due_date": "2026-01-31",
                "currency": "USD",
                "line_items": [
                    {
                        "item_type": "product",
                        "description": "Office Chair - Ergonomic",
                        "item_number": "B08XYZ123",
                        "color": "Black",
                        "size": None,
                        "quantity": 5,
                        "unit_price": "199.99",
                        "amount": "999.95",
                    },
                    {
                        "item_type": "service",
                        "description": "Shipping & Handling",
                        "item_number": None,
                        "color": None,
                        "size": None,
                        "quantity": 1,
                        "unit_price": "49.99",
                        "amount": "49.99",
                    }
                ],
                "totals": {
                    "subtotal": "1049.94",
                    "tax_amount": "84.00",
                    "shipping_cost": "0.00",
                    "discount_amount": "0.00",
                    "total": "1133.94",
                },
            }
        }
    )
