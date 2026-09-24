"""Structured line items extracted from a vendor order PDF."""

from pydantic import BaseModel, Field, FiniteFloat


class VendorOrderItem(BaseModel):
    sku: str | None = Field(description="Item number, preserving leading zeros.")
    product_name: str | None = Field(description="Product description from the PDF.")
    color: str | None = Field(description="Product color from the PDF.")
    variant_name: str | None = Field(description="Size from the PDF.")
    qty: int | None = Field(description="Number of pieces, not cartons or packs.")
    unit_price: FiniteFloat | None = Field(description="Price per piece.")
    total: FiniteFloat | None = Field(description="Printed line total.")


class VendorOrderExtraction(BaseModel):
    items: list[VendorOrderItem]
