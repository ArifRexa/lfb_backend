"""Structured header and line items extracted from a vendor order PDF."""

from pydantic import BaseModel, Field, FiniteFloat


class ExtractedPartyAddress(BaseModel):
    name: str | None = Field(
        description="Company or recipient printed on the Bill To or Ship To label."
    )
    attn: str | None = Field(
        description="Attention line, if printed. Otherwise null."
    )
    address_line1: str | None = Field(description="Street address. Otherwise null.")
    address_line2: str | None = Field(
        description="Second street line, suite, or unit, if printed. Otherwise null."
    )
    city: str | None = Field(description="City. Otherwise null.")
    state: str | None = Field(description="State or region. Otherwise null.")
    postal_code: str | None = Field(description="Postal code. Otherwise null.")


class VendorOrderItem(BaseModel):
    sku: str | None = Field(description="Item number, preserving leading zeros.")
    product_name: str | None = Field(description="Product description from the PDF.")
    color: str | None = Field(description="Product color from the PDF.")
    variant_name: str | None = Field(description="Size from the PDF.")
    qty: int | None = Field(description="Number of pieces, not cartons or packs.")
    unit_price: FiniteFloat | None = Field(description="Price per piece.")
    total: FiniteFloat | None = Field(description="Printed line total.")


class VendorOrderExtraction(BaseModel):
    vendor_name: str | None = Field(
        description=(
            "Selling vendor on the document letterhead, such as S&S Activewear. "
            "Not the Bill To name, Ship To name, or a payment lockbox."
        )
    )
    bill_to_address: ExtractedPartyAddress = Field(
        description="Bill To block. Use null for any part that is not printed."
    )
    ship_to_address: ExtractedPartyAddress = Field(
        description="Ship To block. Use null for any part that is not printed."
    )
    po: str | None = Field(
        description=(
            "Printed PO field as one string of characters. Keep spaces and "
            "letters. Use null when no PO is printed."
        )
    )
    items: list[VendorOrderItem]
