"""
Shipment Management Tools for AI Agents.

Provides tools for:
- Searching and viewing shipments
- Tracking shipment status
- Identifying delayed or at-risk shipments
"""

from typing import Any, Dict, Optional, Type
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
