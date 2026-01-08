"""
Pydantic schemas for Invoice-to-PO matching results.
Designed to match the frontend ReceiveShipmentForm structure.
"""

from decimal import Decimal
from typing import Optional, List
from pydantic import BaseModel, Field, field_validator


class LocationInfo(BaseModel):
    """Location information for inventory."""

    location: str = Field(description="Location ID")
    location_name: str = Field(default="", description="Location name")
    quantity: int = Field(default=0, description="Current quantity at location")
    quantity_delta: int = Field(default=0, description="Quantity to add")
    original_quantity: int = Field(default=0, description="Original quantity")


class ClientOrderInfo(BaseModel):
    """Client order information."""

    id: int
    code: Optional[str] = None
    project_name: Optional[str] = None
    client_name: Optional[str] = None

    @field_validator("code", "project_name", "client_name", mode="before")
    @classmethod
    def convert_to_string(cls, v):
        """Convert to string if it's not already, handle various types gracefully"""
        if v is None:
            return None
        if isinstance(v, str):
            return v
        return str(v)


class MatchedItemForForm(BaseModel):
    """
    A matched item structured for the frontend ReceiveShipmentForm.
    Maps directly to the form's ReceiveItem type.
    """

    # Product identification
    product: int = Field(description="Product ID (parent product if variant)")
    product_label: str = Field(default="", description="Product name")
    variant: Optional[int] = Field(None, description="Variant product ID if applicable")
    variant_label: str = Field(default="", description="Variant name")
    product_color: Optional[str] = Field(None, description="Product color from PO item")

    # Quantities
    quantity: int = Field(description="Ordered quantity from PO")
    receive_quantity: int = Field(default=0, description="Already received quantity")
    adjust_by: int = Field(default=0, description="Suggested quantity to receive from invoice")

    # Locations
    locations: List[LocationInfo] = Field(default_factory=list)

    # Client info
    client: Optional[int] = Field(None, description="Client ID")
    client_order: Optional[ClientOrderInfo] = Field(None)

    # Match info (for display purposes)
    match_confidence: str = Field(
        default="high", description="Match confidence: high, medium, low, none"
    )
    match_score: float = Field(default=0.0, description="Match score 0.0-1.0")

    # Invoice data (for reference/display)
    invoice_description: str = Field(default="", description="Description from invoice")
    invoice_color: Optional[str] = Field(None, description="Color from invoice")
    invoice_size: Optional[str] = Field(None, description="Size from invoice")
    invoice_quantity: int = Field(default=0, description="Quantity on invoice")
    invoice_unit_price: Optional[str] = Field(None, description="Unit price on invoice")

    # Order item reference
    order_item_id: Optional[int] = Field(None, description="OrderItem ID for confirmation")


class MatchedVendorService(BaseModel):
    """A matched vendor service from the invoice."""

    vendor_service_id: Optional[int] = Field(None, description="VendorService ID")
    order_vendor_service_id: Optional[int] = Field(None, description="OrderVendorService ID")
    name: str = Field(default="", description="Service name")
    description: str = Field(default="", description="Service description")
    rate: Optional[str] = Field(None, description="Rate from PO")
    quantity: int = Field(default=0, description="Quantity from PO")
    amount: Optional[str] = Field(None, description="Amount from PO")
    invoice_description: str = Field(default="", description="Description from invoice")
    invoice_quantity: int = Field(default=0, description="Quantity from invoice")
    invoice_unit_price: Optional[str] = Field(None, description="Unit price from invoice")
    invoice_line_total: Optional[str] = Field(None, description="Line total from invoice (qty × price)")
    match_confidence: str = Field(default="none", description="Match confidence")
    match_score: float = Field(default=0.0, description="Match score 0.0-1.0")


class MatchingSummary(BaseModel):
    """Summary statistics for the matching."""

    total_items: int = Field(default=0)
    matched_items: int = Field(default=0)
    unmatched_items: int = Field(default=0)
    match_rate: str = Field(default="0%")


class ConfirmReceiptItem(BaseModel):
    """Single item to receive."""

    order_item_id: int = Field(description="OrderItem database ID")
    quantity: int = Field(description="Quantity to receive")


class ConfirmReceiptRequest(BaseModel):
    """Request schema for confirming invoice receipt."""

    purchase_order_id: int = Field(description="PO ID to update")
    invoice_number: str = Field(description="Invoice number for reference")
    items_to_receive: List[ConfirmReceiptItem] = Field(
        description="List of items to receive with quantities"
    )
    staff_id: Optional[int] = Field(None, description="Staff user ID performing the receipt")
    notes: Optional[str] = Field(None, description="Receipt notes")


class UpdatedOrderItem(BaseModel):
    """Details of an updated order item after receipt confirmation."""

    order_item_id: int
    product_name: str
    quantity_received: int
    new_received_total: int
    ordered_qty: int
    fully_received: bool


class ConfirmReceiptResponse(BaseModel):
    """Response schema for receipt confirmation."""

    success: bool
    message: str
    updated_order_items: List[UpdatedOrderItem] = Field(default_factory=list)
    stock_movements_created: int = Field(default=0)
    purchase_order_fully_received: bool = Field(default=False)


# ==========================================
# New nested structure for invoice matching
# ==========================================


class InvoiceItemMatch(BaseModel):
    """
    Invoice matching information for an order item.
    Nested within the order item response.
    """

    match_confidence: str = Field(
        default="none", description="Match confidence: high, medium, low, none"
    )
    match_score: float = Field(default=0.0, description="Match score 0.0-1.0")
    invoice_description: str = Field(default="", description="Description from invoice")
    invoice_color: Optional[str] = Field(None, description="Color from invoice")
    invoice_size: Optional[str] = Field(None, description="Size from invoice")
    invoice_quantity: int = Field(default=0, description="Quantity on invoice")
    invoice_unit_price: Optional[str] = Field(None, description="Unit price on invoice")
    suggested_receive_quantity: int = Field(
        default=0, description="Suggested quantity to receive based on invoice"
    )
    # Product color from PO item (if available)
    product_color: Optional[str] = Field(None, description="Product color from PO item")
    # Locations for receive shipment form
    locations: List[LocationInfo] = Field(
        default_factory=list, description="Inventory locations for this product"
    )


class InvoiceServiceMatch(BaseModel):
    """
    Invoice matching information for a vendor service.
    Nested within the vendor service response.
    """

    match_confidence: str = Field(default="none", description="Match confidence")
    match_score: float = Field(default=0.0, description="Match score 0.0-1.0")
    invoice_description: str = Field(default="", description="Description from invoice")
    invoice_quantity: int = Field(default=0, description="Quantity from invoice")
    invoice_unit_price: Optional[str] = Field(None, description="Unit price from invoice")
    invoice_line_total: Optional[str] = Field(None, description="Line total from invoice (qty × price)")


class InvoiceTotals(BaseModel):
    """Financial totals from the invoice."""

    subtotal: Optional[str] = Field(None, description="Subtotal before tax/shipping")
    tax_rate: Optional[str] = Field(None, description="Tax rate percentage")
    tax_amount: Optional[str] = Field(None, description="Tax amount")
    shipping_cost: Optional[str] = Field(None, description="Shipping cost")
    discount_amount: Optional[str] = Field(None, description="Discount amount")
    total: Optional[str] = Field(None, description="Grand total")
    amount_paid: Optional[str] = Field(None, description="Amount already paid")
    balance_due: Optional[str] = Field(None, description="Balance due")


class InvoiceMetadata(BaseModel):
    """Metadata about the invoice extraction and matching."""

    invoice_number: str = Field(default="UNKNOWN", description="Invoice number")
    invoice_date: Optional[str] = Field(None, description="Invoice date")
    totals: Optional[InvoiceTotals] = Field(None, description="Invoice financial totals")
    warnings: List[str] = Field(default_factory=list, description="Warning messages")
    summary: MatchingSummary = Field(default_factory=MatchingSummary)
