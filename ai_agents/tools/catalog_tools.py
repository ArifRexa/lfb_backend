"""
LangChain tools for accessing catalog data (WorkTypes, MerchItems, DecorationMethods, DeliveryMethods).

These tools allow the chatbot agent to query available options for project creation.
"""

from typing import Any, Dict, List, Optional, Type
from pydantic import BaseModel, Field
from langchain_core.tools import BaseTool
from project.models import WorkType, MerchItem, DecorationMethod, DeliveryMethod


# WorkType Tools


class GetWorkTypesInput(BaseModel):
    """Input schema for GetWorkTypesTool."""

    category_filter: Optional[str] = Field(
        default=None,
        description="Filter work types by category: 'design', 'merchandise', or 'digital'",
    )


class GetWorkTypesTool(BaseTool):
    """
    Tool to get available work types from the catalog.

    Returns work types with their categories and descriptions to help the agent
    understand what types of projects the client can request.
    """

    name: str = "get_work_types"
    description: str = """
    Get available work types (project categories) from the catalog.
    Use this to show the client what types of projects they can request.
    Each work type has a category (design, merchandise, digital) and description.
    Returns: List of work types with id, name, category, and description.
    """
    args_schema: Type[BaseModel] = GetWorkTypesInput

    def _run(self, category_filter: Optional[str] = None) -> List[Dict[str, Any]]:
        """Execute the tool synchronously."""
        queryset = WorkType.objects.filter(is_active=True)

        if category_filter:
            queryset = queryset.filter(category=category_filter)

        work_types = []
        for wt in queryset.order_by("order", "name"):
            work_types.append(
                {
                    "id": wt.id,
                    "name": wt.name,
                    "category": wt.category,
                    "description": wt.description,
                }
            )

        return work_types


# MerchItem Tools


class GetMerchItemsInput(BaseModel):
    """Input schema for GetMerchItemsTool."""

    work_type_id: Optional[int] = Field(
        default=None,
        description="Filter merch items by work type ID",
    )


class GetMerchItemsTool(BaseTool):
    """
    Tool to get available merchandise items from the catalog.

    Returns merchandise items that can be ordered for a project.
    Each item includes sizing notes and available decoration methods.
    """

    name: str = "get_merch_items"
    description: str = """
    Get available merchandise items from the catalog.
    Use this when the client wants to order branded merchandise (t-shirts, mugs, etc.).
    Each item includes sizing information and available decoration methods.
    Returns: List of merchandise items with id, name, sizing_notes, work_type_id, and available decoration methods.
    """
    args_schema: Type[BaseModel] = GetMerchItemsInput

    def _run(self, work_type_id: Optional[int] = None) -> List[Dict[str, Any]]:
        """Execute the tool synchronously."""
        queryset = MerchItem.objects.filter(is_active=True)

        if work_type_id:
            queryset = queryset.filter(work_type_id=work_type_id)

        merch_items = []
        for item in queryset.order_by("order", "name"):
            # Get available decoration methods for this item
            decoration_methods = [
                {"id": dm.id, "name": dm.name}
                for dm in item.decoration_methods.filter(is_active=True)
            ]

            # Get brand suggestions if any
            brand_suggestions = []
            if item.allow_brand_input:
                brand_suggestions = [
                    {"name": brand.name, "url": brand.url}
                    for brand in item.brands.filter(is_active=True)
                ]

            merch_items.append(
                {
                    "id": item.id,
                    "name": item.name,
                    "work_type_id": item.work_type_id,
                    "work_type_name": item.work_type.name,
                    "sizing_notes": item.sizing_notes,
                    "allow_brand_input": item.allow_brand_input,
                    "allow_size_input": item.allow_size_input,
                    "requires_single_item": item.requires_single_item,
                    "decoration_methods": decoration_methods,
                    "brand_suggestions": brand_suggestions,
                }
            )

        return merch_items


# DecorationMethod Tools


class GetDecorationMethodsInput(BaseModel):
    """Input schema for GetDecorationMethodsTool."""

    pass  # No filters needed


class GetDecorationMethodsTool(BaseTool):
    """
    Tool to get available decoration methods from the catalog.

    Returns decoration methods (screen printing, embroidery, etc.) that can be
    used for merchandise items.
    """

    name: str = "get_decoration_methods"
    description: str = """
    Get available decoration methods (screen printing, embroidery, etc.) from the catalog.
    Use this to help the client choose how their logo/design should be applied to merchandise.
    Each method includes a description and what it's best for.
    Returns: List of decoration methods with id, name, description, and best_for.
    """
    args_schema: Type[BaseModel] = GetDecorationMethodsInput

    def _run(self) -> List[Dict[str, Any]]:
        """Execute the tool synchronously."""
        queryset = DecorationMethod.objects.filter(is_active=True)

        decoration_methods = []
        for dm in queryset.order_by("order", "name"):
            decoration_methods.append(
                {
                    "id": dm.id,
                    "name": dm.name,
                    "description": dm.description,
                    "best_for": dm.best_for,
                }
            )

        return decoration_methods


# DeliveryMethod Tools


class GetDeliveryMethodsInput(BaseModel):
    """Input schema for GetDeliveryMethodsTool."""

    work_type_id: Optional[int] = Field(
        default=None,
        description="Filter delivery methods by work type ID",
    )


class GetDeliveryMethodsTool(BaseTool):
    """
    Tool to get available delivery methods from the catalog.

    Returns delivery methods (shipping, pickup, digital, etc.) available for projects.
    """

    name: str = "get_delivery_methods"
    description: str = """
    Get available delivery methods (shipping, pickup, digital delivery, etc.) from the catalog.
    Use this to help the client choose how they want to receive their completed project.
    Some methods require a shipping address, others don't.
    Returns: List of delivery methods with id, name, and requires_address flag.
    """
    args_schema: Type[BaseModel] = GetDeliveryMethodsInput

    def _run(self, work_type_id: Optional[int] = None) -> List[Dict[str, Any]]:
        """Execute the tool synchronously."""
        if work_type_id:
            # Get delivery methods associated with this work type
            work_type = WorkType.objects.filter(id=work_type_id).first()
            if work_type:
                queryset = work_type.delivery_methods.filter(is_active=True)
            else:
                queryset = DeliveryMethod.objects.filter(is_active=True)
        else:
            queryset = DeliveryMethod.objects.filter(is_active=True)

        delivery_methods = []
        for dm in queryset.order_by("order", "name"):
            delivery_methods.append(
                {
                    "id": dm.id,
                    "name": dm.name,
                    "requires_address": dm.requires_address,
                }
            )

        return delivery_methods
