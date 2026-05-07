"""
Address Management Tools for AI Agents.

Four tools covering all address needs:
- SearchAddressesTool  — read, filter by LFB-owned or client-owned
- GetAddressDetailsTool — read, single address by ID
- CreateAddressTool     — HITL write, new Address row
- UpdateAddressTool     — HITL write, patch existing Address row
"""

from typing import Any, Dict, List, Optional, Type
from pydantic import BaseModel, Field
from langchain_core.tools import BaseTool
from asgiref.sync import sync_to_async


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _serialize_address(addr) -> Dict[str, Any]:
    return {
        "id": addr.id,
        "name": addr.name or None,
        "phone": addr.phone or None,
        "email": addr.email or None,
        "address_line1": addr.address_line1,
        "address_line2": addr.address_line2 or None,
        "city": addr.city,
        "state": addr.state,
        "postal_code": addr.postal_code,
        "is_residential": addr.is_residential,
        "is_billing_address": addr.is_billing_address,
        "is_shipping_address": addr.is_shipping_address,
        "is_default_billing_address": addr.is_default_billing_address,
        "is_default_shipping_address": addr.is_default_shipping_address,
        "user_id": addr.user_id,
        "label": _label(addr),
    }


def _label(addr) -> str:
    parts = [addr.address_line1, addr.city, addr.state, addr.postal_code]
    return ", ".join(p for p in parts if p)


# ---------------------------------------------------------------------------
# SearchAddressesTool
# ---------------------------------------------------------------------------

class SearchAddressesInput(BaseModel):
    query: str = Field(default="", description="Search by name, city, state, or postal code")
    owner_type: str = Field(
        default="any",
        description=(
            "'lfb' = LFB/system addresses (user=null, ship-from/return-to pool); "
            "'client' = client addresses (requires client_id); "
            "'any' = no owner filter"
        ),
    )
    client_id: Optional[int] = Field(default=None, description="Required when owner_type='client'")
    is_shipping_address: Optional[bool] = Field(default=None, description="Filter shipping addresses only")
    is_billing_address: Optional[bool] = Field(default=None, description="Filter billing addresses only")
    limit: int = Field(default=15, description="Max results (capped at 50)")


class SearchAddressesTool(BaseTool):
    """Search addresses by query or owner type. Read-only."""

    name: str = "search_addresses"
    description: str = """
    Search addresses by name, city, state, or postal code.
    Use owner_type='lfb' to find LFB/warehouse addresses (ship-from / return-to candidates).
    Use owner_type='client' with client_id to find a client's shipping addresses.
    Read-only.
    """
    args_schema: Type[BaseModel] = SearchAddressesInput

    def _run(
        self,
        query: str = "",
        owner_type: str = "any",
        client_id: Optional[int] = None,
        is_shipping_address: Optional[bool] = None,
        is_billing_address: Optional[bool] = None,
        limit: int = 15,
    ) -> Dict[str, Any]:
        return self._search_sync(query, owner_type, client_id, is_shipping_address, is_billing_address, min(limit, 50))

    async def _arun(self, **kwargs) -> Dict[str, Any]:
        return await sync_to_async(self._run)(**kwargs)

    def _search_sync(
        self,
        query: str,
        owner_type: str,
        client_id: Optional[int],
        is_shipping_address: Optional[bool],
        is_billing_address: Optional[bool],
        limit: int,
    ) -> Dict[str, Any]:
        from user.models import Address
        from django.db.models import Q

        qs = Address.objects.all()

        # Owner filter
        if owner_type == "lfb":
            qs = qs.filter(user__isnull=True)
        elif owner_type == "client":
            if not client_id:
                return {"error": "client_id is required when owner_type='client'"}
            qs = qs.filter(user_id=client_id)

        # Type filters
        if is_shipping_address is not None:
            qs = qs.filter(is_shipping_address=is_shipping_address)
        if is_billing_address is not None:
            qs = qs.filter(is_billing_address=is_billing_address)

        # Text search
        if query.strip():
            q = query.strip()
            qs = qs.filter(
                Q(name__icontains=q)
                | Q(city__icontains=q)
                | Q(state__icontains=q)
                | Q(postal_code__icontains=q)
                | Q(address_line1__icontains=q)
            )

        total = qs.count()
        results = [_serialize_address(a) for a in qs.order_by("city", "address_line1")[:limit]]

        if not results:
            hint = f"owner_type={owner_type}"
            if client_id:
                hint += f", client_id={client_id}"
            return {"message": f"No addresses found ({hint}).", "count": 0}

        return {"total": total, "showing": len(results), "addresses": results}


# ---------------------------------------------------------------------------
# GetAddressDetailsTool
# ---------------------------------------------------------------------------

class GetAddressDetailsInput(BaseModel):
    address_id: int = Field(description="Address ID to retrieve")


class GetAddressDetailsTool(BaseTool):
    """Get full details of a single address by ID. Read-only."""

    name: str = "get_address_details"
    description: str = "Get all fields of a single address by its ID. Read-only."
    args_schema: Type[BaseModel] = GetAddressDetailsInput

    def _run(self, address_id: int) -> Dict[str, Any]:
        return self._get_sync(address_id)

    async def _arun(self, address_id: int) -> Dict[str, Any]:
        return await sync_to_async(self._get_sync)(address_id)

    def _get_sync(self, address_id: int) -> Dict[str, Any]:
        from user.models import Address

        try:
            addr = Address.objects.select_related("user").get(id=address_id)
        except Address.DoesNotExist:
            return {"error": f"Address {address_id} not found"}

        result = _serialize_address(addr)
        if addr.user:
            result["user"] = {"id": addr.user.id, "name": addr.user.name, "email": addr.user.email}
        else:
            result["user"] = None
            result["owner_note"] = "LFB/system address (no user assigned)"
        return result


# ---------------------------------------------------------------------------
# CreateAddressTool
# ---------------------------------------------------------------------------

class CreateAddressInput(BaseModel):
    address_line1: str = Field(description="Street address line 1")
    city: str = Field(description="City")
    state: str = Field(description="State / province")
    postal_code: str = Field(description="ZIP / postal code")
    name: str = Field(default="", description="Contact name at this address")
    phone: str = Field(default="", description="Phone number")
    email: str = Field(default="", description="Email at this address")
    address_line2: str = Field(default="", description="Suite, floor, etc.")
    is_residential: Optional[bool] = Field(default=None, description="Is this a residential address?")
    is_shipping_address: bool = Field(default=True, description="Mark as shipping address")
    is_billing_address: bool = Field(default=False, description="Mark as billing address")
    is_default_shipping_address: bool = Field(default=False, description="Set as default shipping address for this user")
    is_default_billing_address: bool = Field(default=False, description="Set as default billing address for this user")
    user_id: Optional[int] = Field(
        default=None,
        description="User (client) ID to attach this address to. Leave null for LFB/system addresses (ship-from pool).",
    )


class CreateAddressTool(BaseTool):
    """Create a new address record. Requires HITL approval."""

    name: str = "create_address"
    description: str = """
    Create a new address record.
    - Leave user_id null for LFB/warehouse/system addresses (ship-from / return-to pool).
    - Set user_id to a client's ID for their shipping or billing address.
    Requires HITL approval.
    """
    args_schema: Type[BaseModel] = CreateAddressInput

    def _run(self, **kwargs) -> Dict[str, Any]:
        return self._create_sync(**kwargs)

    async def _arun(self, **kwargs) -> Dict[str, Any]:
        return await sync_to_async(self._create_sync)(**kwargs)

    def _create_sync(
        self,
        address_line1: str,
        city: str,
        state: str,
        postal_code: str,
        name: str = "",
        phone: str = "",
        email: str = "",
        address_line2: str = "",
        is_residential: Optional[bool] = None,
        is_shipping_address: bool = True,
        is_billing_address: bool = False,
        is_default_shipping_address: bool = False,
        is_default_billing_address: bool = False,
        user_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        from user.models import Address, User

        user = None
        if user_id:
            try:
                user = User.objects.get(id=user_id)
            except User.DoesNotExist:
                return {"error": f"User {user_id} not found"}

        try:
            addr = Address.objects.create(
                user=user,
                name=name,
                phone=phone,
                email=email,
                address_line1=address_line1,
                address_line2=address_line2,
                city=city,
                state=state,
                postal_code=postal_code,
                is_residential=is_residential,
                is_shipping_address=is_shipping_address,
                is_billing_address=is_billing_address,
                is_default_shipping_address=is_default_shipping_address,
                is_default_billing_address=is_default_billing_address,
            )
            owner_note = f"attached to user {user_id}" if user_id else "LFB/system address"
            return {
                "success": True,
                "address_id": addr.id,
                "label": _label(addr),
                "owner_note": owner_note,
                "message": f"Address created: {_label(addr)} ({owner_note})",
                "_context_update": {
                    "last_created_address": {"id": addr.id, "label": _label(addr), "user_id": user_id},
                },
            }
        except Exception as e:
            return {"error": f"Failed to create address: {str(e)}"}


# ---------------------------------------------------------------------------
# UpdateAddressTool
# ---------------------------------------------------------------------------

class UpdateAddressInput(BaseModel):
    address_id: int = Field(description="ID of the address to update")
    name: Optional[str] = Field(default=None, description="Contact name")
    phone: Optional[str] = Field(default=None, description="Phone number")
    email: Optional[str] = Field(default=None, description="Email")
    address_line1: Optional[str] = Field(default=None, description="Street line 1")
    address_line2: Optional[str] = Field(default=None, description="Suite, floor, etc.")
    city: Optional[str] = Field(default=None, description="City")
    state: Optional[str] = Field(default=None, description="State")
    postal_code: Optional[str] = Field(default=None, description="ZIP / postal code")
    is_residential: Optional[bool] = Field(default=None, description="Residential flag")
    is_shipping_address: Optional[bool] = Field(default=None)
    is_billing_address: Optional[bool] = Field(default=None)
    is_default_shipping_address: Optional[bool] = Field(default=None)
    is_default_billing_address: Optional[bool] = Field(default=None)


class UpdateAddressTool(BaseTool):
    """Update an existing address. Requires HITL approval."""

    name: str = "update_address"
    description: str = """
    Update fields on an existing address by ID.
    Only provided fields are changed — omitted fields stay as-is.
    Requires HITL approval.
    """
    args_schema: Type[BaseModel] = UpdateAddressInput

    def _run(self, address_id: int, **kwargs) -> Dict[str, Any]:
        return self._update_sync(address_id, **kwargs)

    async def _arun(self, address_id: int, **kwargs) -> Dict[str, Any]:
        return await sync_to_async(self._update_sync)(address_id, **kwargs)

    def _update_sync(self, address_id: int, **kwargs) -> Dict[str, Any]:
        from user.models import Address

        try:
            addr = Address.objects.get(id=address_id)
        except Address.DoesNotExist:
            return {"error": f"Address {address_id} not found"}

        updatable = [
            "name", "phone", "email", "address_line1", "address_line2",
            "city", "state", "postal_code", "is_residential",
            "is_shipping_address", "is_billing_address",
            "is_default_shipping_address", "is_default_billing_address",
        ]
        changed = []
        for field in updatable:
            val = kwargs.get(field)
            if val is not None:
                setattr(addr, field, val)
                changed.append(field)

        if not changed:
            return {"message": "No fields provided to update.", "address_id": address_id}

        try:
            addr.save(update_fields=changed + ["updated_at"])
            return {
                "success": True,
                "address_id": addr.id,
                "label": _label(addr),
                "fields_updated": changed,
                "message": f"Address {addr.id} updated: {', '.join(changed)}",
            }
        except Exception as e:
            return {"error": f"Failed to update address: {str(e)}"}
