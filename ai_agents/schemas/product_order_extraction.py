"""
Pydantic schemas for extracting product and order information from projects.

This is used by ProductOrderGeneratorAgent to identify sellable products
and create sales orders from project requests.
"""

from typing import Optional
from pydantic import BaseModel, Field


class ProductVariant(BaseModel):
    """A product variant (e.g., T-shirt Small, T-shirt Medium)."""

    variant_name: str = Field(
        description="Full variant name (e.g., 'T-shirt Small', 'Mug 11oz')"
    )
    size: Optional[str] = Field(
        default=None,
        description="Size if applicable (Small, Medium, Large, XL, etc.)"
    )
    color: Optional[str] = Field(
        default=None,
        description="Color if mentioned"
    )
    brand: Optional[str] = Field(
        default=None,
        description="Brand preference if mentioned (Gildan, Bella+Canvas, etc.)"
    )
    quantity: int = Field(
        description="Quantity needed for this variant"
    )
    category: Optional[str] = Field(
        default=None,
        description="Product category (Apparel, Promotional, etc.)"
    )


class SellableProduct(BaseModel):
    """A sellable product identified in the project."""

    product_name: str = Field(
        description="Base product name (e.g., 'T-shirt', 'Mug', 'Hoodie')"
    )
    total_quantity: int = Field(
        description="Total quantity across all variants"
    )
    has_variants: bool = Field(
        description="Whether this product has variants (sizes, colors, etc.)"
    )
    variants: list[ProductVariant] = Field(
        default_factory=list,
        description="List of variants if has_variants is True"
    )
    category: Optional[str] = Field(
        default=None,
        description="Product category"
    )
    estimated_unit_price: Optional[float] = Field(
        default=None,
        description="Estimated unit price if can be inferred"
    )


class ProductOrderExtraction(BaseModel):
    """Complete extraction of sellable products and order information."""

    has_sellable_products: bool = Field(
        description="Whether this project involves sellable physical/digital products"
    )
    products: list[SellableProduct] = Field(
        default_factory=list,
        description="List of sellable products identified"
    )
    order_summary: str = Field(
        default="",
        description="Brief summary of what needs to be ordered"
    )
    notes: str = Field(
        default="",
        description="Additional notes, special requirements, or ambiguities"
    )
