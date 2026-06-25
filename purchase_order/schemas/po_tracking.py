"""
Pydantic schemas for PO tracking email processing.
Used for structured output from LLM when extracting PO status updates from email body text.
"""

from typing import Optional

from pydantic import BaseModel, Field, field_validator

from purchase_order.constants import OrderStatusChoices


class VendorEmailStatusUpdate(BaseModel):
    """
    Structured output from LLM for text-only email PO status extraction.

    Extracted from vendor email body/subject when no PDF attachment is present.
    """

    po_code: Optional[int] = Field(None, description="Numeric PO code found in email text")
    detected_status: Optional[str] = Field(
        None,
        description="Detected order status from email text. One of the OrderStatusChoices values.",
    )
    tracking_number: Optional[str] = Field(None, description="Shipping tracking number if mentioned")
    status_description: Optional[str] = Field(None, description="Verbatim status update text from email")
    is_po_related: bool = Field(
        default=False,
        description="Whether this email is about a PO status update (shipped, delivered, accepted, etc.)",
    )

    @field_validator("detected_status", mode="before")
    @classmethod
    def validate_detected_status(cls, v):
        if v is None:
            return None
        if isinstance(v, str):
            cleaned = v.strip().lower().replace(" ", "_")
            valid_statuses = {choice.value for choice in OrderStatusChoices}
            if cleaned in valid_statuses:
                return cleaned
            for choice in OrderStatusChoices:
                if cleaned == choice.label.lower().replace(" ", "_"):
                    return choice.value
            return None
        return v
