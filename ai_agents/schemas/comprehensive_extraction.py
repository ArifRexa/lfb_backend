"""
Comprehensive Project Information Extraction

Enhanced Pydantic schemas for extracting ALL project information
from natural language conversations.
"""

from typing import Optional, List
from pydantic import BaseModel, Field, field_validator
from datetime import date


def _coerce_optional_int(value):
    """Convert LLM-emitted placeholders ('<UNKNOWN>', '', 'null', 'N/A') to None.

    Without this, Pydantic raises a ValidationError when the LLM can't determine
    a numeric ID and emits a string placeholder, which crashes project creation.
    """
    if value is None:
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        cleaned = value.strip().strip("<>").lower()
        if cleaned in ("", "unknown", "n/a", "none", "null", "tbd", "?"):
            return None
        try:
            return int(cleaned)
        except (TypeError, ValueError):
            return None
    return None


class MerchItemDetails(BaseModel):
    """Details for a single merchandise item."""
    item_name: str = Field(description="Name of merchandise item (e.g., 'T-Shirt', 'Mug', 'Hat')")
    item_id: Optional[int] = Field(None, description="Database ID of the merch item if selected from catalog. Use null if unknown.")
    quantity: Optional[int] = Field(None, description="Total number of items requested")

    @field_validator("item_id", "quantity", mode="before")
    @classmethod
    def _coerce_merch_ints(cls, v):
        return _coerce_optional_int(v)
    sizes: Optional[str] = Field(None, description="Size breakdown (e.g., '10 Small, 20 Medium, 15 Large, 5 XL')")
    brand_preference: Optional[str] = Field(None, description="Brand preference if mentioned (e.g., 'Gildan', 'Nike')")
    decoration_method: Optional[str] = Field(None, description="Decoration method (e.g., 'Screen Printing', 'Embroidery')")
    decoration_method_id: Optional[int] = Field(None, description="Database ID of decoration method if selected. Use null if unknown.")

    @field_validator("decoration_method_id", mode="before")
    @classmethod
    def _coerce_decoration_method_id(cls, v):
        return _coerce_optional_int(v)
    design_details: Optional[str] = Field(None, description="What will be printed/applied (logo, text, graphic, etc.)")
    additional_notes: Optional[str] = Field(None, description="Any additional notes about this item")


class ComprehensiveProjectExtraction(BaseModel):
    """
    Complete extraction of all project information from conversation.

    This schema captures EVERYTHING discussed about the project including
    database IDs when items are selected from the catalog.
    """

    # === BASIC PROJECT INFO ===
    project_name: str = Field(
        description="Project name/title. REQUIRED - extract even if informal."
    )

    work_type_name: str = Field(
        description=(
            "Exact name of the work type as shown from get_work_types tool. "
            "Examples: 'Logo Design', 'Print Design', 'Apparel', 'Promotional Items', "
            "'Website', 'Email Template', 'Social Graphics', etc."
        )
    )

    work_type_id: Optional[int] = Field(
        None,
        description="Database ID of the selected work type from get_work_types tool. Use null if unknown."
    )

    @field_validator("work_type_id", mode="before")
    @classmethod
    def _coerce_work_type_id(cls, v):
        return _coerce_optional_int(v)

    work_type_category: Optional[str] = Field(
        None,
        description="Category of work type: 'design', 'merchandise', or 'digital'"
    )

    # === DESCRIPTIONS ===
    short_description: str = Field(
        description=(
            "Brief 1-2 sentence description of what the client wants. "
            "Focus on the main deliverable. Keep it concise and clear."
        )
    )

    detailed_requirements: str = Field(
        description=(
            "Detailed list of ALL specific requirements, features, items, quantities, "
            "specifications mentioned. Include everything: pages, features, items, sizes, "
            "colors, dimensions, file formats, special requests, etc. "
            "Be comprehensive - capture every detail discussed."
        )
    )

    # === TIMELINE & PRIORITY ===
    deadline_mentioned: Optional[str] = Field(
        None,
        description=(
            "When they need it completed. Examples: 'next week', 'end of month', "
            "'January 15', 'in 2 weeks', 'ASAP'. Extract exactly as mentioned."
        )
    )

    urgency_level: str = Field(
        default="medium",
        description=(
            "How urgent is this project? Options: 'urgent' (ASAP, rush, emergency), "
            "'high' (soon, important, tight deadline), 'medium' (normal timeline), "
            "'low' (flexible, no rush). Infer from deadline and tone."
        )
    )

    # === MERCHANDISE-SPECIFIC ===
    is_merchandise: bool = Field(
        default=False,
        description="True if this is a merchandise/product order (t-shirts, mugs, promotional items, etc.)"
    )

    merchandise_items: List[MerchItemDetails] = Field(
        default_factory=list,
        description="List of all merchandise items discussed. Only populate if is_merchandise=True."
    )

    # === DELIVERY & SHIPPING ===
    delivery_method_mentioned: Optional[str] = Field(
        None,
        description="Exact name of delivery method as shown from get_delivery_methods tool"
    )

    delivery_method_id: Optional[int] = Field(
        None,
        description="Database ID of the selected delivery method from get_delivery_methods tool. Use null if unknown."
    )

    @field_validator("delivery_method_id", mode="before")
    @classmethod
    def _coerce_delivery_method_id(cls, v):
        return _coerce_optional_int(v)

    delivery_date_mentioned: Optional[str] = Field(
        None,
        description=(
            "When they need it delivered. Examples: 'December 20th', 'by next Friday', "
            "'same as deadline'. Extract exactly as mentioned."
        )
    )

    needs_shipping_address: bool = Field(
        default=False,
        description=(
            "True only when the selected delivery method has requires_address=true "
            "(e.g. ship to client). False for pickup and digital — not inferred from merchandise alone."
        ),
    )

    shipping_name: Optional[str] = Field(None, description="Full name for shipping recipient")
    shipping_address: Optional[str] = Field(None, description="Street address (line 1)")
    shipping_city: Optional[str] = Field(None, description="City")
    shipping_state: Optional[str] = Field(None, description="State/Province")
    shipping_zip: Optional[str] = Field(None, description="ZIP/Postal code")

    # === DESIGN & STYLE (for design work types) ===
    purpose_or_goal: Optional[str] = Field(
        None,
        description="Purpose or goal of the project (e.g., 'company event', 'brand refresh', 'product launch')"
    )

    style_preferences: Optional[str] = Field(
        None,
        description=(
            "Design style preferences: colors, fonts, mood, aesthetic, inspirations. "
            "Examples: 'modern and minimal', 'bright colors', 'professional corporate look'"
        )
    )

    color_preferences: Optional[str] = Field(
        None,
        description="Specific colors or color schemes mentioned"
    )

    target_audience: Optional[str] = Field(
        None,
        description="Who is the target audience? Who will use/see this?"
    )

    file_formats_needed: Optional[str] = Field(
        None,
        description="File formats needed (PDF, PNG, AI, SVG, EPS, JPG, etc.)"
    )

    client_has_design_file: bool = Field(
        default=False,
        description=(
            "True if the client said they already have artwork ready to upload "
            "(e.g. design file, logo file). False if they need LFB to create art, "
            "said they have no file, or never mentioned having a file."
        ),
    )

    dimensions_or_size: Optional[str] = Field(
        None,
        description="Physical dimensions or size specifications (e.g., '8.5x11', 'large', '1920x1080px')"
    )

    specific_content_elements: Optional[str] = Field(
        None,
        description="Specific content to include (text, logos, images, taglines, etc.)"
    )

    design_inspirations: Optional[str] = Field(
        None,
        description="Reference examples, websites, or designs they like"
    )

    # === DIGITAL/WEBSITE SPECIFIC ===
    digital_scope: Optional[str] = Field(
        None,
        description="For digital projects: number of pages, screens, slides, or overall scope"
    )

    digital_features: Optional[str] = Field(
        None,
        description="For digital projects: key features, functionality, or capabilities needed"
    )

    technical_requirements: Optional[str] = Field(
        None,
        description="For digital projects: platform, hosting, CMS, responsive requirements, etc."
    )

    content_readiness: Optional[str] = Field(
        None,
        description="Whether client has content ready or needs help creating it"
    )

    # === SPECIAL REQUIREMENTS ===
    special_requirements: Optional[str] = Field(
        None,
        description="Any special requirements, constraints, technical needs, or unique requests"
    )

    budget_mentioned: Optional[str] = Field(
        None,
        description="Budget or price range if mentioned"
    )

    existing_materials: Optional[str] = Field(
        None,
        description="Existing materials, branding, content, or assets they have"
    )

    # === CLIENT INFORMATION (optional) ===
    client_name: Optional[str] = Field(
        None,
        description="Client name if mentioned (e.g., 'John Smith', 'Acme Corp'). Only extract if explicitly discussed."
    )

    client_email: Optional[str] = Field(
        None,
        description="Client email if mentioned. Only extract if explicitly provided."
    )

    client_identifier: Optional[str] = Field(
        None,
        description=(
            "Any client identifier mentioned: name, email, phone, or client code/ID. "
            "Only extract if the user explicitly provided client information."
        )
    )

    # === METADATA ===
    extraction_confidence: str = Field(
        default="high",
        description="Confidence level: 'high' (clearly stated), 'medium' (implied), 'low' (uncertain)"
    )

    missing_info: List[str] = Field(
        default_factory=list,
        description="List of information that seems important but wasn't discussed"
    )


class BriefGenerationContext(BaseModel):
    """Context for generating professional HTML brief."""
    project_name: str
    work_type: str
    short_description: str
    detailed_requirements: str
    deadline: Optional[str]
    style_preferences: Optional[str]
    target_audience: Optional[str]
    merchandise_items: List[MerchItemDetails]
    special_requirements: Optional[str]
    conversation_summary: str
