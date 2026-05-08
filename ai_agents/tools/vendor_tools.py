"""
Vendor Management Tools for AI Agents.

Adds write tools for vendor CRUD operations:
- UpdateVendorTool - update vendor fields
- UpdateVendorIsActiveTool - soft-delete/restore vendor

Read tools are in purchase_order_tools.py:
- SearchVendorsTool
- GetVendorDetailsTool
- GetVendorServicePricingTool
- SuggestVendorTypeAndListTool

All writes are registered for HITL approval in ai_agents/hitl/config.py.
"""

from typing import Any, Dict, Optional, Type

from asgiref.sync import sync_to_async
from django.db import transaction
from pydantic import BaseModel, Field
from langchain_core.tools import BaseTool


# ---------------------------------------------------------------------------
# Vendor: update core fields
# ---------------------------------------------------------------------------


class UpdateVendorInput(BaseModel):
    vendor_id: int = Field(description="Vendor id to update")
    name: Optional[str] = Field(default=None, description="Vendor name")
    email: Optional[str] = Field(default=None, description="Vendor email")
    website: Optional[str] = Field(default=None, description="Vendor website URL")
    phone_number: Optional[str] = Field(default=None, description="Vendor phone number")
    address: Optional[str] = Field(default=None, description="Vendor address")
    mailing_address: Optional[str] = Field(default=None, description="Mailing address")
    tax_id: Optional[str] = Field(default=None, description="Tax ID")
    account_number: Optional[str] = Field(default=None, description="Account number")
    vendor_type: Optional[str] = Field(
        default=None,
        description="Type: product, service, other"
    )
    lead_time_days: Optional[int] = Field(
        default=None,
        description="Typical lead time in days"
    )
    charges_shipping: Optional[bool] = Field(
        default=None,
        description="Whether vendor typically charges shipping"
    )
    notes: Optional[str] = Field(default=None, description="Internal notes")
    path_place_order: Optional[str] = Field(
        default=None,
        description="Integration path for place_order function"
    )
    path_cancel_order: Optional[str] = Field(
        default=None,
        description="Integration path for cancel_order function"
    )


class UpdateVendorTool(BaseTool):
    name: str = "update_vendor"
    description: str = (
        "Update a Vendor's fields: name, email, website, phone, address, "
        "mailing_address, tax_id, account_number, vendor_type, lead_time_days, "
        "charges_shipping, notes, or integration paths. Requires approval."
    )
    args_schema: Type[BaseModel] = UpdateVendorInput

    def _run(
        self,
        vendor_id: int,
        name: Optional[str] = None,
        email: Optional[str] = None,
        website: Optional[str] = None,
        phone_number: Optional[str] = None,
        address: Optional[str] = None,
        mailing_address: Optional[str] = None,
        tax_id: Optional[str] = None,
        account_number: Optional[str] = None,
        vendor_type: Optional[str] = None,
        lead_time_days: Optional[int] = None,
        charges_shipping: Optional[bool] = None,
        notes: Optional[str] = None,
        path_place_order: Optional[str] = None,
        path_cancel_order: Optional[str] = None,
    ) -> Dict[str, Any]:
        return self._sync(
            vendor_id, name, email, website, phone_number, address,
            mailing_address, tax_id, account_number, vendor_type,
            lead_time_days, charges_shipping, notes, path_place_order, path_cancel_order
        )

    async def _arun(self, **kwargs) -> Dict[str, Any]:
        return await sync_to_async(self._sync)(**kwargs)

    def _sync(
        self,
        vendor_id: int,
        name: Optional[str],
        email: Optional[str],
        website: Optional[str],
        phone_number: Optional[str],
        address: Optional[str],
        mailing_address: Optional[str],
        tax_id: Optional[str],
        account_number: Optional[str],
        vendor_type: Optional[str],
        lead_time_days: Optional[int],
        charges_shipping: Optional[bool],
        notes: Optional[str],
        path_place_order: Optional[str],
        path_cancel_order: Optional[str],
    ) -> Dict[str, Any]:
        from purchase_order.models.vendor import Vendor
        from purchase_order.constants import VendorTypeChoices

        try:
            vendor = Vendor.objects.get(id=vendor_id)
        except Vendor.DoesNotExist:
            return {"error": f"Vendor {vendor_id} not found"}

        valid_vendor_types = [c.value for c in VendorTypeChoices]
        if vendor_type is not None and vendor_type not in valid_vendor_types:
            return {"error": f"Invalid vendor_type '{vendor_type}'. Valid: {valid_vendor_types}"}

        update_fields = []

        if name is not None:
            vendor.name = name
            update_fields.append("name")
        if email is not None:
            vendor.email = email
            update_fields.append("email")
        if website is not None:
            vendor.website = website
            update_fields.append("website")
        if phone_number is not None:
            vendor.phone_number = phone_number
            update_fields.append("phone_number")
        if address is not None:
            vendor.address = address
            update_fields.append("address")
        if mailing_address is not None:
            vendor.mailing_address = mailing_address
            update_fields.append("mailing_address")
        if tax_id is not None:
            vendor.tax_id = tax_id
            update_fields.append("tax_id")
        if account_number is not None:
            vendor.account_number = account_number
            update_fields.append("account_number")
        if vendor_type is not None:
            vendor.vendor_type = vendor_type
            update_fields.append("vendor_type")
        if lead_time_days is not None:
            vendor.lead_time_days = lead_time_days
            update_fields.append("lead_time_days")
        if charges_shipping is not None:
            vendor.charges_shipping = charges_shipping
            update_fields.append("charges_shipping")
        if notes is not None:
            vendor.notes = notes
            update_fields.append("notes")
        if path_place_order is not None:
            vendor.path_place_order = path_place_order
            update_fields.append("path_place_order")
        if path_cancel_order is not None:
            vendor.path_cancel_order = path_cancel_order
            update_fields.append("path_cancel_order")

        if not update_fields:
            return {"error": "No fields to update"}

        vendor.save(update_fields=update_fields)
        return {
            "success": True,
            "vendor_id": vendor.id,
            "vendor_name": vendor.name,
            "updated_fields": update_fields,
        }


# ---------------------------------------------------------------------------
# Vendor: soft-delete via is_active
# ---------------------------------------------------------------------------


class UpdateVendorIsActiveInput(BaseModel):
    vendor_id: int = Field(description="Vendor id")
    is_active: bool = Field(
        description="True to activate (restore), False to deactivate (soft-delete)"
    )


class UpdateVendorIsActiveTool(BaseTool):
    name: str = "update_vendor_is_active"
    description: str = (
        "Activate or deactivate a Vendor (soft-delete). "
        "Deactivated vendors are hidden from search; historical references remain. "
        "Requires approval."
    )
    args_schema: Type[BaseModel] = UpdateVendorIsActiveInput

    def _run(self, vendor_id: int, is_active: bool) -> Dict[str, Any]:
        return self._sync(vendor_id, is_active)

    async def _arun(self, vendor_id: int, is_active: bool) -> Dict[str, Any]:
        return await sync_to_async(self._sync)(vendor_id, is_active)

    def _sync(self, vendor_id: int, is_active: bool) -> Dict[str, Any]:
        from purchase_order.models.vendor import Vendor

        try:
            vendor = Vendor.objects.get(id=vendor_id)
        except Vendor.DoesNotExist:
            return {"error": f"Vendor {vendor_id} not found"}

        old = vendor.is_active
        vendor.is_active = bool(is_active)
        vendor.save(update_fields=["is_active"])
        return {
            "success": True,
            "vendor_id": vendor.id,
            "vendor_name": vendor.name,
            "old_is_active": old,
            "new_is_active": vendor.is_active,
        }