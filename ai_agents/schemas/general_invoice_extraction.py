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
    """Individual line item from any invoice - can be product or service"""

    item_type: LineItemType = Field(
        default=LineItemType.SERVICE,
        description="Type of item: 'product' for physical goods, 'service' for subscriptions/services"
    )
    description: str = Field(description="Item/service description")
    item_number: Optional[str] = Field(None, description="SKU, item number, or product code")
    color: Optional[str] = Field(None, description="Color (for products)")
    size: Optional[str] = Field(None, description="Size (for products)")
    quantity: int = Field(default=1, description="Quantity")
    unit_price: Decimal = Field(description="Price per unit")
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
    """Complete extracted invoice data for general invoices (products + services)"""

    vendor_name: str = Field(description="Vendor/company name")
    invoice_number: Optional[str] = Field(None, description="Invoice or receipt number")
    invoice_date: Optional[date] = Field(None, description="Invoice date")
    due_date: Optional[date] = Field(None, description="Payment due date")
    currency: str = Field(default="USD", description="Currency code")
    line_items: list[GeneralLineItem] = Field(
        description="List of products and services on invoice"
    )
    totals: GeneralInvoiceTotals = Field(description="Invoice totals")
    notes: Optional[str] = Field(None, description="Additional notes or payment info")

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
