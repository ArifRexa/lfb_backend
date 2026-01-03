"""
Pydantic schemas for AI-powered invoice extraction.
Used to enforce structured output from GPT-4o-mini vision model.
"""

from datetime import date
from decimal import Decimal
from typing import Optional
from pydantic import BaseModel, Field, field_validator, ConfigDict


class VendorInfo(BaseModel):
    """Vendor/Supplier information from invoice"""

    name: str = Field(description="Vendor company name")
    address: Optional[str] = Field(None, description="Vendor street address")
    city: Optional[str] = Field(None, description="City")
    state: Optional[str] = Field(None, description="State/Province code")
    zip_code: Optional[str] = Field(None, description="ZIP/Postal code")
    country: Optional[str] = Field(None, description="Country")
    phone: Optional[str] = Field(None, description="Phone number")
    email: Optional[str] = Field(None, description="Email address")
    website: Optional[str] = Field(None, description="Website URL")
    tax_id: Optional[str] = Field(None, description="Tax ID or EIN")
    account_number: Optional[str] = Field(
        None, description="Customer account number with vendor"
    )


class BillingAddress(BaseModel):
    """Billing address information"""

    name: Optional[str] = Field(None, description="Company or person name")
    attention: Optional[str] = Field(None, description="Attention to person")
    street_address: Optional[str] = Field(None, description="Street address")
    city: Optional[str] = Field(None, description="City")
    state: Optional[str] = Field(None, description="State/Province")
    zip_code: Optional[str] = Field(None, description="ZIP/Postal code")
    country: Optional[str] = Field(None, description="Country")
    phone: Optional[str] = Field(None, description="Phone number")
    email: Optional[str] = Field(None, description="Email address")


class ShippingAddress(BaseModel):
    """Shipping/Delivery address information"""

    name: Optional[str] = Field(None, description="Company or person name")
    attention: Optional[str] = Field(None, description="Attention to person")
    street_address: Optional[str] = Field(None, description="Street address")
    city: Optional[str] = Field(None, description="City")
    state: Optional[str] = Field(None, description="State/Province")
    zip_code: Optional[str] = Field(None, description="ZIP/Postal code")
    country: Optional[str] = Field(None, description="Country")
    shipping_method: Optional[str] = Field(
        None, description="Shipping method (UPS, FedEx, etc.)"
    )


class InvoiceLineItem(BaseModel):
    """Individual line item on invoice"""

    item_number: Optional[str] = Field(None, description="SKU or item number")
    description: str = Field(description="Product/service description")
    color: Optional[str] = Field(None, description="Color if applicable")
    size: Optional[str] = Field(None, description="Size if applicable")
    quantity: int = Field(description="Quantity ordered")
    unit_price: Decimal = Field(description="Price per unit")
    line_total: Decimal = Field(description="Total for this line (qty * price)")

    @field_validator("unit_price", "line_total", mode="before")
    @classmethod
    def parse_decimal(cls, v):
        """Convert string currency to Decimal"""
        if isinstance(v, str):
            # Remove currency symbols and commas
            cleaned = v.replace("$", "").replace(",", "").strip()
            return Decimal(cleaned)
        return v


class InvoiceTotals(BaseModel):
    """Invoice totals and financial information"""

    subtotal: Decimal = Field(description="Subtotal before tax and shipping")
    tax_rate: Optional[Decimal] = Field(None, description="Tax rate percentage")
    tax_amount: Decimal = Field(default=Decimal("0.00"), description="Tax amount")
    shipping_cost: Decimal = Field(
        default=Decimal("0.00"), description="Shipping and handling cost"
    )
    discount_amount: Decimal = Field(
        default=Decimal("0.00"), description="Discount amount if any"
    )
    total: Decimal = Field(description="Grand total amount")
    amount_paid: Decimal = Field(
        default=Decimal("0.00"), description="Amount already paid/credited"
    )
    balance_due: Decimal = Field(description="Outstanding balance")

    @field_validator("tax_rate", mode="before")
    @classmethod
    def parse_tax_rate(cls, v):
        """Parse tax rate, handle percentage strings like '0.0%' or '5.5%'"""
        if v is None:
            return None
        if isinstance(v, str):
            # Remove % symbol and whitespace
            cleaned = v.replace("%", "").strip()
            if not cleaned:
                return None
            return Decimal(cleaned)
        return v

    @field_validator(
        "subtotal",
        "tax_amount",
        "shipping_cost",
        "discount_amount",
        "total",
        "amount_paid",
        "balance_due",
        mode="before",
    )
    @classmethod
    def parse_decimal(cls, v, info):
        """Convert string currency to Decimal, handle None values"""
        if v is None:
            # Return default for optional fields
            field_name = info.field_name
            if field_name in ["tax_amount", "shipping_cost", "discount_amount", "amount_paid"]:
                return Decimal("0.00")
            # For required fields like subtotal, total, balance_due - return 0 as fallback
            return Decimal("0.00")
        if isinstance(v, str):
            cleaned = v.replace("$", "").replace(",", "").strip()
            if not cleaned:
                return Decimal("0.00")
            return Decimal(cleaned)
        return v


class InvoiceMetadata(BaseModel):
    """Invoice metadata and unique identifiers"""

    invoice_number: str = Field(default="UNKNOWN", description="Invoice number")
    invoice_date: Optional[date] = Field(None, description="Invoice date")
    due_date: Optional[date] = Field(None, description="Payment due date")
    po_number: Optional[str] = Field(
        None,
        description="Customer's Purchase Order number - the PO code from 'PO:' field on invoice. "
        "This is the customer's internal reference, NOT the vendor's order number."
    )
    order_number: Optional[str] = Field(
        None,
        description="Vendor's internal order number - the 'Order:' field on invoice. "
        "This is the vendor's reference, NOT the customer's PO number."
    )
    work_order_number: Optional[str] = Field(None, description="Work order number")
    tracking_number: Optional[str] = Field(None, description="Shipping tracking number")
    terms: Optional[str] = Field(None, description="Payment terms (Net 30, etc.)")
    currency: str = Field(default="USD", description="Currency code")

    @field_validator("invoice_number", mode="before")
    @classmethod
    def parse_invoice_number(cls, v):
        """Handle None invoice_number, default to UNKNOWN"""
        if v is None or v == "":
            return "UNKNOWN"
        return str(v)

    @field_validator("currency", mode="before")
    @classmethod
    def parse_currency(cls, v):
        """Handle None currency, default to USD"""
        if v is None or v == "":
            return "USD"
        return v

    @field_validator("invoice_date", "due_date", mode="before")
    @classmethod
    def parse_date(cls, v):
        """Parse date from various formats, return None if unparseable"""
        if v is None:
            return None
        if isinstance(v, date):
            return v
        if isinstance(v, str):
            from datetime import datetime

            # Try common date formats
            for fmt in ["%m/%d/%Y", "%Y-%m-%d", "%m-%d-%Y", "%d/%m/%Y"]:
                try:
                    return datetime.strptime(v, fmt).date()
                except ValueError:
                    continue
            # If no format matches, return None instead of failing
            # This handles cases like "Due on receipt", "NET 30", etc.
            return None
        # For any other type, return None
        return None


class ExtractedInvoiceData(BaseModel):
    """Complete extracted invoice data structure"""

    vendor: VendorInfo = Field(description="Vendor/supplier information")
    billing_address: Optional[BillingAddress] = Field(
        None, description="Bill to address"
    )
    shipping_address: Optional[ShippingAddress] = Field(
        None, description="Ship to address"
    )
    metadata: InvoiceMetadata = Field(description="Invoice metadata and numbers")
    line_items: list[InvoiceLineItem] = Field(
        description="List of products/services on invoice"
    )
    totals: InvoiceTotals = Field(description="Invoice totals and amounts")
    notes: Optional[str] = Field(
        None, description="Additional notes or special instructions"
    )

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "vendor": {
                    "name": "S&S Activewear",
                    "address": "220 Remington Blvd",
                    "city": "Bolingbrook",
                    "state": "IL",
                    "zip_code": "60440",
                    "phone": "800-523-2155",
                },
                "billing_address": {
                    "name": "Loaded For Bear",
                    "street_address": "673 S Cooper St",
                    "city": "Memphis",
                    "state": "TN",
                    "zip_code": "38104",
                },
                "metadata": {
                    "invoice_number": "93447082",
                    "invoice_date": "2025-12-19",
                    "due_date": "2026-01-18",
                    "order_number": "68781507",
                    "terms": "Net 30",
                },
                "line_items": [
                    {
                        "description": "Hanes - Unisex EcoSmart Hooded Sweatshirt",
                        "color": "Light Blue",
                        "size": "S",
                        "quantity": 15,
                        "unit_price": "9.29",
                        "line_total": "139.35",
                    }
                ],
                "totals": {
                    "subtotal": "680.70",
                    "tax_amount": "0.00",
                    "shipping_cost": "0.00",
                    "total": "680.70",
                    "balance_due": "680.70",
                },
            }
        }
    )
