"""
Shipment Management Tools for AI Agents.

Provides tools for:
- Searching and viewing shipments
- Tracking shipment status
- Identifying delayed or at-risk shipments
"""

import json
from typing import Any, Dict, List, Optional, Type
from pydantic import BaseModel, Field
from langchain_core.tools import BaseTool
from asgiref.sync import sync_to_async
from django.db.models import Q


# =============================================================================
# SEARCH SHIPMENTS
# =============================================================================


class SearchShipmentsInput(BaseModel):
    query: str = Field(default="", description="Search by tracking number, client name, or order code")
    status: Optional[str] = Field(
        default=None,
        description="Filter by status: pending, placed, accepted, in_transit, out_for_delivery, delivered, returned",
    )
    client_id: Optional[int] = Field(default=None, description="Filter by client ID")
    limit: int = Field(default=10, description="Max results")


class SearchShipmentsTool(BaseTool):
    """Search shipments by tracking number, client, or status. Read-only."""

    name: str = "search_shipments"
    description: str = """
    Search shipments by tracking number, client name, status, or order code.
    Returns list with key details including status and tracking info.
    Read-only.
    """
    args_schema: Type[BaseModel] = SearchShipmentsInput

    def _run(self, query: str = "", status: Optional[str] = None, client_id: Optional[int] = None, limit: int = 10) -> Dict[str, Any]:
        return self._search_sync(query, status, client_id, min(limit, 30))

    async def _arun(self, query: str = "", status: Optional[str] = None, client_id: Optional[int] = None, limit: int = 10) -> Dict[str, Any]:
        return await sync_to_async(self._search_sync)(query, status, client_id, min(limit, 30))

    def _search_sync(self, query: str, status: Optional[str], client_id: Optional[int], limit: int) -> Dict[str, Any]:
        from client.models import Shipment

        qs = Shipment.objects.select_related("client", "order").all()

        if query:
            qs = qs.filter(
                Q(tracking_number__icontains=query)
                | Q(client__name__icontains=query)
                | Q(order__code__icontains=query)
            )
        if status:
            qs = qs.filter(status=status)
        if client_id:
            qs = qs.filter(client_id=client_id)

        total = qs.count()
        results = []
        for s in qs.order_by("-created_at")[:limit]:
            results.append({
                "id": s.id,
                "tracking_number": s.tracking_number or None,
                "ship_via": s.ship_via or None,
                "client": s.client.name if s.client else None,
                "order_code": s.order.code if s.order else None,
                "status": s.status,
                "status_description": s.status_description or None,
                "placed_at": str(s.placed_at) if s.placed_at else None,
                "delivered_at": str(s.delivered_at) if s.delivered_at else None,
                "is_shipstation": s.is_shipstation_order,
                "created_at": str(s.created_at),
            })

        if not results:
            return {"message": "No shipments found.", "count": 0}

        return {"total_matches": total, "showing": len(results), "shipments": results}


# =============================================================================
# GET SHIPMENT DETAILS
# =============================================================================


class GetShipmentDetailsInput(BaseModel):
    shipment_id: int = Field(description="Shipment ID")


class GetShipmentDetailsTool(BaseTool):
    """Get full shipment details with items and tracking info. Read-only."""

    name: str = "get_shipment_details"
    description: str = """
    Get full shipment details including items, addresses, tracking info,
    status history, and delivery timestamps.
    Read-only.
    """
    args_schema: Type[BaseModel] = GetShipmentDetailsInput

    def _run(self, shipment_id: int) -> Dict[str, Any]:
        return self._get_sync(shipment_id)

    async def _arun(self, shipment_id: int) -> Dict[str, Any]:
        return await sync_to_async(self._get_sync)(shipment_id)

    def _get_sync(self, shipment_id: int) -> Dict[str, Any]:
        from client.models import Shipment

        try:
            s = Shipment.objects.select_related(
                "client", "order", "ship_from_address", "ship_to_address"
            ).prefetch_related("items__product").get(id=shipment_id)
        except Shipment.DoesNotExist:
            return {"error": f"Shipment {shipment_id} not found"}

        items = []
        for item in s.items.all():
            items.append({
                "product": item.product.name if item.product else None,
                "color": item.color or None,
                "quantity": item.quantity,
            })

        # Build status timeline
        timeline = {}
        for status_field in ["pending_at", "placed_at", "accepted_at", "in_transit_at",
                             "out_for_delivery_at", "delivered_at", "returned_at"]:
            val = getattr(s, status_field, None)
            if val:
                timeline[status_field.replace("_at", "")] = str(val)

        return {
            "id": s.id,
            "tracking_number": s.tracking_number or None,
            "ship_via": s.ship_via or None,
            "client": {"id": s.client_id, "name": s.client.name} if s.client else None,
            "order": {"id": s.order_id, "code": s.order.code} if s.order else None,
            "status": s.status,
            "status_description": s.status_description or None,
            "ship_from": str(s.ship_from_address) if s.ship_from_address else None,
            "ship_to": str(s.ship_to_address) if s.ship_to_address else None,
            "is_shipstation": s.is_shipstation_order,
            "shipstation_id": s.shipstation_shipment_id or None,
            "items": items,
            "timeline": timeline,
            "created_at": str(s.created_at),
        }


# =============================================================================
# GET DELAYED SHIPMENTS
# =============================================================================


class GetDelayedShipmentsInput(BaseModel):
    days_threshold: int = Field(default=7, description="Consider shipments delayed if placed more than N days ago and not delivered")
    client_id: Optional[int] = Field(default=None, description="Filter by client ID")
    limit: int = Field(default=20, description="Max results")


class GetDelayedShipmentsTool(BaseTool):
    """Identify delayed or at-risk shipments. Read-only."""

    name: str = "get_delayed_shipments"
    description: str = """
    Find shipments that may be delayed — placed more than N days ago
    and not yet delivered. Useful for proactive risk identification.
    Read-only.
    """
    args_schema: Type[BaseModel] = GetDelayedShipmentsInput

    def _run(self, days_threshold: int = 7, client_id: Optional[int] = None, limit: int = 20) -> Dict[str, Any]:
        return self._get_sync(days_threshold, client_id, min(limit, 50))

    async def _arun(self, days_threshold: int = 7, client_id: Optional[int] = None, limit: int = 20) -> Dict[str, Any]:
        return await sync_to_async(self._get_sync)(days_threshold, client_id, min(limit, 50))

    def _get_sync(self, days_threshold: int, client_id: Optional[int], limit: int) -> Dict[str, Any]:
        from client.models import Shipment
        from django.utils import timezone
        from datetime import timedelta

        cutoff = timezone.now() - timedelta(days=days_threshold)

        qs = Shipment.objects.select_related("client", "order").filter(
            created_at__lt=cutoff
        ).exclude(
            status__in=["delivered", "returned"]
        )

        if client_id:
            qs = qs.filter(client_id=client_id)

        total = qs.count()
        results = []
        for s in qs.order_by("created_at")[:limit]:
            days_old = (timezone.now() - s.created_at).days
            results.append({
                "id": s.id,
                "tracking_number": s.tracking_number or None,
                "client": s.client.name if s.client else None,
                "order_code": s.order.code if s.order else None,
                "status": s.status,
                "days_since_created": days_old,
                "placed_at": str(s.placed_at) if s.placed_at else None,
                "created_at": str(s.created_at),
            })

        if not results:
            return {"message": f"No delayed shipments found (threshold: {days_threshold} days).", "count": 0}

        return {
            "total_delayed": total,
            "showing": len(results),
            "threshold_days": days_threshold,
            "delayed_shipments": results,
        }


# =============================================================================
# GET SHIPMENT SUMMARY
# =============================================================================


class GetShipmentSummaryInput(BaseModel):
    client_id: Optional[int] = Field(default=None, description="Filter by client ID")


class GetShipmentSummaryTool(BaseTool):
    """Get shipment summary stats. Read-only."""

    name: str = "get_shipment_summary"
    description: str = """
    Get shipment summary: total shipments, by status breakdown,
    recently delivered, pending/in-transit counts.
    Read-only.
    """
    args_schema: Type[BaseModel] = GetShipmentSummaryInput

    def _run(self, client_id: Optional[int] = None) -> Dict[str, Any]:
        return self._get_sync(client_id)

    async def _arun(self, client_id: Optional[int] = None) -> Dict[str, Any]:
        return await sync_to_async(self._get_sync)(client_id)

    def _get_sync(self, client_id: Optional[int]) -> Dict[str, Any]:
        from client.models import Shipment
        from client.constants import ShipmentStatusChoices

        qs = Shipment.objects.all()
        if client_id:
            qs = qs.filter(client_id=client_id)

        total = qs.count()
        by_status = {}
        for status_val, status_label in ShipmentStatusChoices.choices:
            count = qs.filter(status=status_val).count()
            if count > 0:
                by_status[status_val] = count

        return {
            "total_shipments": total,
            "by_status": by_status,
        }


# =============================================================================
# RESOLVE SHIPMENT CONTEXT  (one-shot pre-fill from task or order)
# =============================================================================


class ResolveShipmentContextInput(BaseModel):
    task_id: Optional[int] = Field(default=None, description="Task ID — resolves via Task → CustomerOrder → items")
    order_id: Optional[int] = Field(default=None, description="Customer Order ID — resolves directly")


class ResolveShipmentContextTool(BaseTool):
    """
    Resolve everything needed to pre-fill a new shipment from a task or order.
    Returns: order details, all CO items, client info, client ship-to addresses,
    and LFB/system addresses (ship-from / return-to pool).
    Read-only.
    """

    name: str = "resolve_shipment_context"
    description: str = """
    Given a task_id OR order_id, fetch all context needed to create a shipment:
    - The linked customer order (CO) and its items (product, qty, color)
    - The client and their shipping addresses (ship-to candidates)
    - LFB/system addresses (ship-from / return-to candidates)
    - A 'missing' list flagging any gaps (no items, no client address, no LFB address)
    Call this FIRST before asking the user anything about the shipment.
    Read-only.
    """
    args_schema: Type[BaseModel] = ResolveShipmentContextInput

    def _run(self, task_id: Optional[int] = None, order_id: Optional[int] = None) -> Dict[str, Any]:
        return self._resolve_sync(task_id, order_id)

    async def _arun(self, task_id: Optional[int] = None, order_id: Optional[int] = None) -> Dict[str, Any]:
        return await sync_to_async(self._resolve_sync)(task_id, order_id)

    def _resolve_sync(self, task_id: Optional[int], order_id: Optional[int]) -> Dict[str, Any]:
        from client.models import Order, OrderItem
        from user.models import Address

        if not task_id and not order_id:
            return {"error": "Provide task_id or order_id to resolve shipment context."}

        order = None

        # Resolve via task
        if task_id and not order_id:
            from project.models import Task
            try:
                task = Task.objects.select_related(
                    "customer_order__client", "customer_order__project", "project__client"
                ).get(id=task_id)
            except Task.DoesNotExist:
                return {"error": f"Task {task_id} not found"}

            if task.customer_order_id:
                order_id = task.customer_order_id
            else:
                # Try reverse lookup
                co = Order.objects.filter(task_id=task_id).select_related("client", "project").first()
                if co:
                    order = co
                else:
                    return {
                        "error": (
                            f"Task {task_id} has no linked customer order. "
                            "Link the task to a CO first, or provide order_id directly."
                        ),
                        "task_id": task_id,
                        "task_name": task.name,
                    }

        # Resolve order
        if not order:
            try:
                order = Order.objects.select_related("client", "project").get(id=order_id)
            except Order.DoesNotExist:
                return {"error": f"Customer order {order_id} not found"}

        # Order items
        items = []
        for item in order.items.select_related("product__parent").all():
            product_name = item.product.name if item.product else "Unknown"
            items.append({
                "order_item_id": item.id,
                "product_id": item.product_id,
                "product_name": product_name,
                "color": item.color or None,
                "quantity": item.quantity,
                "variant_id": item.product_id if (item.product and item.product.parent_id) else None,
                "parent_product_name": item.product.parent.name if (item.product and item.product.parent_id) else None,
            })

        # Client shipping addresses (ship-to)
        ship_to_options = []
        if order.client_id:
            for addr in Address.objects.filter(
                user_id=order.client_id, is_shipping_address=True
            ).order_by("-is_default_shipping_address", "city"):
                ship_to_options.append({
                    "id": addr.id,
                    "label": f"{addr.address_line1}, {addr.city}, {addr.state} {addr.postal_code}",
                    "name": addr.name or None,
                    "is_default": addr.is_default_shipping_address,
                })

        # LFB/system addresses (ship-from / return-to pool)
        lfb_addresses = []
        for addr in Address.objects.filter(user__isnull=True).order_by("city", "address_line1"):
            lfb_addresses.append({
                "id": addr.id,
                "label": f"{addr.address_line1}, {addr.city}, {addr.state} {addr.postal_code}",
                "name": addr.name or None,
                "is_shipping": addr.is_shipping_address,
            })

        # Gap detection
        missing = []
        if not items:
            missing.append("no_co_items")
        if not ship_to_options:
            missing.append("no_client_shipping_address")
        if not lfb_addresses:
            missing.append("no_lfb_address")

        return {
            "task_id": task_id,
            "order": {
                "id": order.id,
                "code": order.code,
                "status": order.status,
                "client_id": order.client_id,
                "project_id": order.project_id,
                "project_name": order.project.name if order.project else None,
            },
            "items": items,
            "client": {
                "id": order.client.id,
                "name": order.client.name,
                "email": order.client.email,
            } if order.client else None,
            "ship_to_options": ship_to_options,
            "lfb_addresses": lfb_addresses,
            "missing": missing,
            "summary": (
                f"CO-{order.id:03d}: {len(items)} item(s), "
                f"{len(ship_to_options)} client address(es), "
                f"{len(lfb_addresses)} LFB address(es)"
            ),
        }


# =============================================================================
# CREATE SHIPMENT
# =============================================================================


class ShipmentItemInput(BaseModel):
    order_item_id: int = Field(description="ID of the OrderItem being shipped")
    product_id: int = Field(description="Product (or variant) ID")
    quantity: int = Field(description="Quantity being shipped")
    color: str = Field(default="", description="Color if applicable")


class CreateShipmentInput(BaseModel):
    order_id: int = Field(description="Customer Order (CO) ID")
    client_id: int = Field(description="Client user ID")
    ship_to_address_id: int = Field(description="Address ID for the destination (client's address)")
    ship_from_address_id: int = Field(description="Address ID for the origin (LFB warehouse/system address)")
    return_to_address_id: int = Field(description="Address ID for returns (usually same as ship-from)")
    items: List[ShipmentItemInput] = Field(description="Items to include in this shipment")
    tracking_number: Optional[str] = Field(default=None, description="Manual tracking number; leave null to add later")
    ship_via: str = Field(default="", description="Carrier name e.g. FedEx, UPS, USPS")


class CreateShipmentTool(BaseTool):
    """
    Create a new Shipment + ShipmentItems for a customer order.
    Shipment starts in PENDING status. ShipStation fires only when
    the user later sets status → PLACED in the UI.
    Requires HITL approval.
    """

    name: str = "create_shipment"
    description: str = """
    Create a new shipment for a customer order in PENDING status.
    Includes all provided items as ShipmentItems.
    ShipStation tracking is NOT triggered here — it fires when the user
    sets the shipment status to 'placed' in the UI.
    Call resolve_shipment_context first to get order/item/address data.
    Requires HITL approval.
    """
    args_schema: Type[BaseModel] = CreateShipmentInput

    def _run(self, **kwargs) -> Dict[str, Any]:
        return self._create_sync(**kwargs)

    async def _arun(self, **kwargs) -> Dict[str, Any]:
        return await sync_to_async(self._create_sync)(**kwargs)

    def _create_sync(
        self,
        order_id: int,
        client_id: int,
        ship_to_address_id: int,
        ship_from_address_id: int,
        return_to_address_id: int,
        items: list,
        tracking_number: Optional[str] = None,
        ship_via: str = "",
    ) -> Dict[str, Any]:
        from client.models import Shipment, ShipmentItem, Order
        from user.models import Address
        from inventory.models import Product
        from django.db import transaction

        # Validate order
        try:
            order = Order.objects.get(id=order_id)
        except Order.DoesNotExist:
            return {"error": f"Customer order {order_id} not found"}

        # Validate addresses
        addr_ids = {ship_to_address_id, ship_from_address_id, return_to_address_id}
        found_addrs = {a.id: a for a in Address.objects.filter(id__in=addr_ids)}
        for addr_id in addr_ids:
            if addr_id not in found_addrs:
                return {"error": f"Address {addr_id} not found"}

        # Normalize items — HITL form may return a JSON string if user edited the field
        if isinstance(items, str):
            try:
                items = json.loads(items)
            except (json.JSONDecodeError, ValueError):
                return {"error": "Items field is malformed — expected a JSON array."}

        # Validate items list
        if not items:
            return {"error": "At least one item is required to create a shipment."}

        try:
            with transaction.atomic():
                shipment = Shipment.objects.create(
                    order=order,
                    client_id=client_id,
                    ship_to_address_id=ship_to_address_id,
                    ship_from_address_id=ship_from_address_id,
                    return_to_address_id=return_to_address_id,
                    tracking_number=tracking_number or None,
                    ship_via=ship_via,
                    status="pending",
                )

                # Normalize items (Pydantic models or dicts)
                created_items = []
                for raw in items:
                    item_data = raw if isinstance(raw, dict) else raw.model_dump()
                    try:
                        product = Product.objects.get(id=item_data["product_id"])
                    except Product.DoesNotExist:
                        raise ValueError(f"Product {item_data['product_id']} not found")

                    si = ShipmentItem.objects.create(
                        shipment=shipment,
                        product=product,
                        client_order_item_id=item_data.get("order_item_id"),
                        quantity=item_data["quantity"],
                        color=item_data.get("color", ""),
                    )
                    created_items.append({
                        "shipment_item_id": si.id,
                        "product": product.name,
                        "quantity": si.quantity,
                        "color": si.color or None,
                    })

            return {
                "success": True,
                "shipment_id": shipment.id,
                "order_code": order.code,
                "status": shipment.status,
                "items_created": len(created_items),
                "items": created_items,
                "tracking_number": tracking_number or None,
                "message": (
                    f"Shipment #{shipment.id} created for {order.code} — status: Pending. "
                    "When goods are packed and ready, change status to 'Placed' in the "
                    "Shipments page to trigger ShipStation tracking."
                ),
                "_context_update": {
                    "shipment": {"id": shipment.id, "order_id": order_id, "status": "pending"},
                    "order": {"id": order.id, "code": order.code},
                },
            }

        except Exception as e:
            return {"error": f"Failed to create shipment: {str(e)}"}


# =============================================================================
# UPDATE SHIPMENT
# =============================================================================


class UpdateShipmentInput(BaseModel):
    shipment_id: int = Field(description="Shipment ID to update")
    ship_via: Optional[str] = Field(default=None, description="Shipping carrier or method e.g. FedEx, UPS, USPS, DHL")
    tracking_number: Optional[str] = Field(default=None, description="Manual tracking number")
    status_description: Optional[str] = Field(default=None, description="Additional status notes")


class UpdateShipmentTool(BaseTool):
    """
    Update editable fields on an existing shipment: ship_via, tracking_number, status_description.
    Does NOT change status (use the status workflow for that).
    Requires HITL approval.
    """

    name: str = "update_shipment"
    description: str = """
    Update editable fields on an existing shipment:
    - ship_via: carrier name (FedEx, UPS, USPS, DHL, etc.)
    - tracking_number: manual tracking number
    - status_description: additional notes about the shipment status
    Does NOT change shipment status — use the status workflow for that.
    Requires HITL approval.
    """
    args_schema: Type[BaseModel] = UpdateShipmentInput

    def _run(self, shipment_id: int, ship_via: Optional[str] = None,
             tracking_number: Optional[str] = None, status_description: Optional[str] = None) -> Dict[str, Any]:
        return self._update_sync(shipment_id, ship_via, tracking_number, status_description)

    async def _arun(self, shipment_id: int, ship_via: Optional[str] = None,
                    tracking_number: Optional[str] = None, status_description: Optional[str] = None) -> Dict[str, Any]:
        return await sync_to_async(self._update_sync)(shipment_id, ship_via, tracking_number, status_description)

    def _update_sync(self, shipment_id: int, ship_via: Optional[str],
                     tracking_number: Optional[str], status_description: Optional[str]) -> Dict[str, Any]:
        from client.models import Shipment

        try:
            shipment = Shipment.objects.get(id=shipment_id)
        except Shipment.DoesNotExist:
            return {"error": f"Shipment {shipment_id} not found"}

        update_fields = []
        changes = {}

        if ship_via is not None:
            shipment.ship_via = ship_via.strip()
            update_fields.append("ship_via")
            changes["ship_via"] = ship_via.strip()

        if tracking_number is not None:
            shipment.tracking_number = tracking_number.strip() or None
            update_fields.append("tracking_number")
            changes["tracking_number"] = tracking_number.strip() or None

        if status_description is not None:
            shipment.status_description = status_description.strip()
            update_fields.append("status_description")
            changes["status_description"] = status_description.strip()

        if not update_fields:
            return {"error": "No fields provided to update. Provide at least one of: ship_via, tracking_number, status_description."}

        update_fields.append("updated_at")
        Shipment.objects.filter(pk=shipment_id).update(**{f: getattr(shipment, f) for f in update_fields if f != "updated_at"})

        return {
            "success": True,
            "shipment_id": shipment_id,
            "updated_fields": update_fields,
            "changes": changes,
            "message": f"Shipment #{shipment_id} updated: {', '.join(f'{k}={v}' for k, v in changes.items())}",
        }
