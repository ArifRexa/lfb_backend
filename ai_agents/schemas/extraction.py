"""
Pydantic schemas for extracting structured information from conversations.

These schemas are used with LLM structured output to extract project details
from natural language conversations.
"""

from typing import Optional, List
from pydantic import BaseModel, Field


class MerchItemExtraction(BaseModel):
    """Extracted information about a merchandise item."""

    merch_item_name: Optional[str] = Field(
        None, description="Name of the merchandise item (e.g., 'T-Shirt', 'Mug')"
    )
    quantity: Optional[int] = Field(None, description="Quantity requested")
    sizes: Optional[str] = Field(
        None, description="Sizes requested (e.g., 'S, M, L, XL')"
    )
    brand: Optional[str] = Field(None, description="Brand preference if mentioned")
    decoration_method_name: Optional[str] = Field(
        None, description="Decoration method (e.g., 'Screen Printing', 'Embroidery')"
    )


class ProjectInfoExtraction(BaseModel):
    """
    Structured extraction of project information from conversation.

    This schema is used with LLM structured output to extract all project details
    mentioned in the conversation so far.
    """

    # Basic project info
    project_name: Optional[str] = Field(
        None,
        description="Project name or title if mentioned. Extract even partial names.",
    )

    work_type_name: Optional[str] = Field(
        None,
        description="Type of project: Design, Merchandise, Digital, etc. Extract the category mentioned.",
    )

    project_description: Optional[str] = Field(
        None,
        description="Description of what the client wants created. Include all details mentioned.",
    )

    # Priority and timeline
    priority_mentioned: Optional[str] = Field(
        None,
        description="Priority level mentioned: urgent, high, medium, low, or related terms like 'ASAP', 'rush', 'no hurry'",
    )

    desired_due_date: Optional[str] = Field(
        None,
        description="Due date mentioned. Extract dates in ISO format (YYYY-MM-DD) if possible, or as mentioned.",
    )

    # Delivery information
    delivery_method_name: Optional[str] = Field(
        None,
        description="How they want to receive it: shipping, pickup, digital delivery, etc.",
    )

    ship_to_name: Optional[str] = Field(
        None, description="Name for shipping address if mentioned"
    )

    ship_to_address: Optional[str] = Field(
        None, description="Street address for shipping if mentioned"
    )

    ship_to_city: Optional[str] = Field(None, description="City for shipping")

    ship_to_state: Optional[str] = Field(None, description="State for shipping")

    ship_to_zip: Optional[str] = Field(None, description="ZIP code for shipping")

    # Merchandise items
    merch_items: List[MerchItemExtraction] = Field(
        default_factory=list,
        description="List of merchandise items mentioned. Extract all items discussed.",
    )

    # Style and design preferences
    style_preferences: Optional[str] = Field(
        None,
        description="Style preferences mentioned: colors, fonts, mood, aesthetic, references, etc.",
    )

    target_audience: Optional[str] = Field(
        None, description="Target audience or use case mentioned"
    )

    brand_guidelines: Optional[str] = Field(
        None, description="Any brand guidelines or existing materials mentioned"
    )

    special_requirements: Optional[str] = Field(
        None, description="Special requirements, constraints, or unique requests"
    )

    # Confidence and extraction metadata
    extraction_confidence: str = Field(
        default="medium",
        description="Confidence level: high (client explicitly stated), medium (implied), low (uncertain)",
    )

    missing_critical_info: List[str] = Field(
        default_factory=list,
        description="List of critical information that seems to be missing and should be asked about",
    )


class IntentClassification(BaseModel):
    """Classification of user's intent in the current message."""

    intent: str = Field(
        description="Primary intent: create_project, provide_info, ask_question, confirm, modify, cancel, other"
    )

    confidence: str = Field(
        description="Confidence level: high, medium, low"
    )

    sub_intent: Optional[str] = Field(
        None,
        description="More specific intent if applicable (e.g., 'specify_size', 'change_deadline', 'add_item')",
    )

    requires_clarification: bool = Field(
        default=False,
        description="True if the message is unclear and requires clarification"
    )
