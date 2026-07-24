"""
Purchase Order Management Tools for AI Agents.

Provides tools for:
- Searching and viewing purchase orders
- Creating purchase orders
- Updating PO status
- Receiving shipments
- Vendor search and details
"""

from decimal import Decimal
from typing import Any, ClassVar, Dict, List, Optional, Type
from pydantic import BaseModel, Field
from langchain_core.tools import BaseTool
from asgiref.sync import sync_to_async
from django.db.models import Q, Sum


# =============================================================================
# SEARCH PURCHASE ORDERS
# =============================================================================


class SearchPurchaseOrdersInput(BaseModel):
    query: str = Field(default="", description="Search by PO code, vendor name, or tracking number")
    status: Optional[str] = Field(default=None, description="Filter by status: pending, placed, accepted, in_transit, out_for_delivery, delivered, returned")
    vendor_id: Optional[int] = Field(default=None, description="Filter by vendor ID")
    project_id: Optional[int] = Field(default=None, description="Filter by project ID (via sale order)")
    limit: int = Field(default=10, description="Max results to return")


class SearchPurchaseOrdersTool(BaseTool):
    """
    Search purchase orders by code, vendor, status, or project.
    Read-only.
    """

    name: str = "search_purchase_orders"
    description: str = """
    Search purchase orders by code, vendor name, status, or project.
    Returns list of POs with key details.
    Read-only.
    """
    args_schema: Type[BaseModel] = SearchPurchaseOrdersInput

    def _run(self, query: str = "", status: Optional[str] = None, vendor_id: Optional[int] = None, project_id: Optional[int] = None, limit: int = 10) -> Dict[str, Any]:
        return self._search_sync(query, status, vendor_id, project_id, min(limit, 30))

    async def _arun(self, query: str = "", status: Optional[str] = None, vendor_id: Optional[int] = None, project_id: Optional[int] = None, limit: int = 10) -> Dict[str, Any]:
        return await sync_to_async(self._search_sync)(query, status, vendor_id, project_id, min(limit, 30))

    def _search_sync(self, query: str, status: Optional[str], vendor_id: Optional[int], project_id: Optional[int], limit: int) -> Dict[str, Any]:
        from purchase_order.models import Order

        qs = Order.objects.select_related("vendor").all()

        if query:
            # Try numeric code match first
            code_q = Q()
            if query.isdigit():
                code_q = Q(code=int(query))
            qs = qs.filter(
                code_q
                | Q(vendor__name__icontains=query)
                | Q(tracking_number__icontains=query)
            )
        if status:
            qs = qs.filter(status=status)
        if vendor_id:
            qs = qs.filter(vendor_id=vendor_id)
        if project_id:
            qs = qs.filter(sale_order__project_id=project_id)

        total = qs.count()
        results = []
        for po in qs.order_by("-created_at")[:limit]:
            results.append({
                "id": po.id,
                "code": po.code,
                "vendor": po.vendor.name,
                "vendor_id": po.vendor_id,
                "status": po.status,
                "order_date": str(po.order_date) if po.order_date else None,
                "due_date": str(po.due_date) if po.due_date else None,
                "tracking_number": po.tracking_number or None,
                "shipping_cost": float(po.shipping_cost),
                "tax_amount": float(po.tax_amount),
            })

        if not results:
            return {"message": "No purchase orders found.", "count": 0}

        return {"total_matches": total, "showing": len(results), "purchase_orders": results}


# =============================================================================
# GET PURCHASE ORDER DETAILS
# =============================================================================


class GetPurchaseOrderDetailsInput(BaseModel):
    po_identifier: str = Field(description="PO ID or code number")


class GetPurchaseOrderDetailsTool(BaseTool):
    """
    Get full details of a purchase order including items, vendor services, and shipping info.
    Read-only.
    """

    name: str = "get_purchase_order_details"
    description: str = """
    Get full details of a purchase order by ID or code.
    Returns items, vendor services, status, shipping info, and costs.
    Read-only.
    """
    args_schema: Type[BaseModel] = GetPurchaseOrderDetailsInput

    def _run(self, po_identifier: str) -> Dict[str, Any]:
        return self._get_sync(po_identifier)

    async def _arun(self, po_identifier: str) -> Dict[str, Any]:
        return await sync_to_async(self._get_sync)(po_identifier)

    def _get_sync(self, po_identifier: str) -> Dict[str, Any]:
        from purchase_order.models import Order

        po = None
        if po_identifier.isdigit():
            po = Order.objects.filter(
                Q(id=int(po_identifier)) | Q(code=int(po_identifier))
            ).select_related("vendor").first()
        if not po:
            return {"error": f"Purchase order not found: {po_identifier}"}

        items = []
        for item in po.items.select_related("product", "product__parent").all():
            items.append({
                "id": item.id,
                "product_name": item.product.name if item.product else None,
                "parent_product": item.product.parent.name if item.product and item.product.parent else None,
                "quantity": item.quantity,
                "received_quantity": item.received_quantity,
                "unit_cost": float(item.unit_cost) if item.unit_cost else None,
                "amount": float(item.amount) if item.amount else None,
                "color": item.color or None,
            })

        vendor_services = []
        for vs in po.vendor_services.select_related("vendor_service").all():
            vendor_services.append({
                "id": vs.id,
                "service_name": vs.vendor_service.name if vs.vendor_service else None,
                "description": vs.description,
                "rate": float(vs.rate),
                "quantity": vs.quantity,
                "amount": float(vs.amount),
            })

        return {
            "id": po.id,
            "code": po.code,
            "vendor": {"id": po.vendor.id, "name": po.vendor.name},
            "status": po.status,
            "order_date": str(po.order_date) if po.order_date else None,
            "due_date": str(po.due_date) if po.due_date else None,
            "tracking_number": po.tracking_number or None,
            "ship_via": po.ship_via or None,
            "shipping_cost": float(po.shipping_cost),
            "tax_amount": float(po.tax_amount),
            "message_to_vendor": po.message_to_vendor or None,
            "items": items,
            "vendor_services": vendor_services,
            "items_fully_received": po.is_order_items_fully_received,
            "_context_update": {
                "purchase_order": {"id": po.id, "code": po.code}
            },
        }


# =============================================================================
# CREATE PURCHASE ORDER
# =============================================================================


class CreatePurchaseOrderInput(BaseModel):
    task_id: int = Field(description="Task ID — task must have a linked customer order (CO). PO items are fetched directly from the CO in the DB.")
    vendor_id: int = Field(description="ID of the vendor")
    order_date: str = Field(description="Order date YYYY-MM-DD")
    due_date: Optional[str] = Field(default=None, description="Expected delivery date YYYY-MM-DD")
    message_to_vendor: str = Field(default="", description="Message or notes for the vendor")
    ship_via: Optional[str] = Field(default=None, description="Carrier/shipping method (e.g. UPS, FedEx)")
    shipping_cost: Optional[float] = Field(default=None, description="Shipping cost in dollars")
    tax_amount: Optional[float] = Field(default=None, description="Tax amount in dollars")
    attn_to: Optional[str] = Field(default=None, description="Attention to (person name for blind shipping)")
    is_blind_shipping: bool = Field(default=False, description="Whether to use blind shipping")
    unit_cost_override: Optional[float] = Field(
        default=None,
        description="Single unit cost applied to ALL items. If omitted, uses each CO item's existing unit_cost. Use this when the user specifies one price for all items (e.g. '$10 each').",
    )


class CreatePurchaseOrderTool(BaseTool):
    """
    Create a new purchase order for a vendor.
    Requires HITL approval before saving.
    """

    name: str = "create_purchase_order"
    description: str = """
    Create a new purchase order with vendor, items, and dates.
    Auto-generates a PO code. Returns the created PO details.
    """
    args_schema: Type[BaseModel] = CreatePurchaseOrderInput

    def _run(self, **kwargs) -> Dict[str, Any]:
        return self._create_sync(**kwargs)

    async def _arun(self, **kwargs) -> Dict[str, Any]:
        return await sync_to_async(self._create_sync)(**kwargs)

    def _create_sync(
        self,
        task_id: int,
        vendor_id: int,
        order_date: str,
        due_date: Optional[str] = None,
        message_to_vendor: str = "",
        ship_via: Optional[str] = None,
        shipping_cost: Optional[float] = None,
        tax_amount: Optional[float] = None,
        attn_to: Optional[str] = None,
        is_blind_shipping: bool = False,
        unit_cost_override: Optional[float] = None,
    ) -> Dict[str, Any]:
        from purchase_order.models import Order, OrderItem
        from purchase_order.models.vendor import Vendor
        from project.models import Task
        from client.models import OrderItem as COItem
        from datetime import date as date_type
        from django.db import transaction

        # Enforce: task must exist and have a linked CO
        try:
            task = Task.objects.select_related("customer_order").get(id=task_id)
        except Task.DoesNotExist:
            return {"error": f"Task {task_id} not found."}

        if not task.customer_order_id:
            return {
                "error": (
                    f"Task {task_id} has no linked customer order. "
                    "Link a CO to this task first using update_task_customer_order, then create the PO."
                )
            }

        sale_order = task.customer_order

        # Fetch CO items directly from the DB — never trust LLM-passed IDs
        co_items = list(
            COItem.objects.select_related("product", "order__client")
            .filter(order=sale_order)
        )
        if not co_items:
            return {"error": f"Customer order CO-{sale_order.id:03d} has no items."}

        try:
            vendor = Vendor.objects.get(id=vendor_id)
        except Vendor.DoesNotExist:
            return {"error": f"Vendor with ID {vendor_id} not found"}

        try:
            parsed_order_date = date_type.fromisoformat(order_date)
        except ValueError:
            return {"error": f"Invalid order_date format: {order_date}. Use YYYY-MM-DD."}

        parsed_due_date = None
        if due_date:
            try:
                parsed_due_date = date_type.fromisoformat(due_date)
            except ValueError:
                pass

        unit_cost_dec = (
            Decimal(str(unit_cost_override)).quantize(Decimal("0.001"))
            if unit_cost_override is not None else None
        )

        try:
            with transaction.atomic():
                po = Order(
                    vendor=vendor,
                    order_date=parsed_order_date,
                    due_date=parsed_due_date,
                    message_to_vendor=message_to_vendor,
                    code=Order.generate_code(),
                    ship_via=ship_via or "",
                    is_blind_shipping=is_blind_shipping,
                    attn_to=attn_to or "",
                    sale_order=sale_order,
                )
                if shipping_cost is not None:
                    po.shipping_cost = Decimal(str(shipping_cost)).quantize(Decimal("0.001"))
                if tax_amount is not None:
                    po.tax_amount = Decimal(str(tax_amount)).quantize(Decimal("0.001"))
                po.save()

                created_items = []
                for co_item in co_items:
                    if not co_item.product_id:
                        continue
                    item_cost = unit_cost_dec
                    if item_cost is None and co_item.unit_cost is not None:
                        item_cost = Decimal(str(co_item.unit_cost)).quantize(Decimal("0.001"))
                    oi = OrderItem(
                        order=po,
                        product=co_item.product,
                        quantity=co_item.quantity,
                        unit_cost=item_cost,
                        color=co_item.color or "",
                        client_order_item=co_item,
                        client=co_item.order.client if co_item.order.client else None,
                    )
                    oi.save()
                    created_items.append({
                        "product": co_item.product.name if co_item.product else str(co_item.product_id),
                        "quantity": oi.quantity,
                        "unit_cost": float(oi.unit_cost) if oi.unit_cost else None,
                        "color": oi.color or None,
                    })

            # Auto-link the task to this PO (task_id is always present and validated above)
            Task.objects.filter(id=task_id).update(purchase_order=po)

            return {
                "success": True,
                "po_id": po.id,
                "code": po.code,
                "vendor": vendor.name,
                "order_date": str(po.order_date),
                "due_date": str(po.due_date) if po.due_date else None,
                "ship_via": po.ship_via or None,
                "items_count": len(created_items),
                "items": created_items,
                "linked_task_id": task_id,
                "linked_co_id": sale_order.id,
                "message": (
                    f"Purchase order {po.code} created for {vendor.name}. "
                    f"Linked to task #{task_id} and CO-{str(sale_order.id).zfill(3)}."
                ),
                "_context_update": {
                    "purchase_order": {"id": po.id, "code": po.code}
                },
            }
        except Exception as e:
            return {"error": f"Failed to create purchase order: {str(e)}"}


# =============================================================================
# UPDATE PURCHASE ORDER STATUS
# =============================================================================


class UpdatePurchaseOrderStatusInput(BaseModel):
    po_id: int = Field(description="ID of the purchase order")
    new_status: str = Field(description="New status: pending, placed, accepted, in_transit, out_for_delivery, delivered, returned")
    tracking_number: Optional[str] = Field(default=None, description="Tracking number (optional, useful for in_transit)")
    status_description: Optional[str] = Field(default=None, description="Additional status details")


class UpdatePurchaseOrderStatusTool(BaseTool):
    """
    Update a purchase order's status. Requires HITL approval.
    """

    name: str = "update_purchase_order_status"
    description: str = """
    Update PO status (e.g. placed, in_transit, delivered).
    Optionally set tracking number and status notes.
    """
    args_schema: Type[BaseModel] = UpdatePurchaseOrderStatusInput

    def _run(self, po_id: int, new_status: str, tracking_number: Optional[str] = None, status_description: Optional[str] = None) -> Dict[str, Any]:
        return self._update_sync(po_id, new_status, tracking_number, status_description)

    async def _arun(self, po_id: int, new_status: str, tracking_number: Optional[str] = None, status_description: Optional[str] = None) -> Dict[str, Any]:
        return await sync_to_async(self._update_sync)(po_id, new_status, tracking_number, status_description)

    def _update_sync(self, po_id: int, new_status: str, tracking_number: Optional[str], status_description: Optional[str]) -> Dict[str, Any]:
        from purchase_order.models import Order
        from purchase_order.constants import OrderStatusChoices

        valid_statuses = [c.value for c in OrderStatusChoices]
        if new_status not in valid_statuses:
            return {"error": f"Invalid status '{new_status}'. Valid: {valid_statuses}"}

        try:
            po = Order.objects.get(id=po_id)
        except Order.DoesNotExist:
            return {"error": f"Purchase order {po_id} not found"}

        old_status = po.status
        po.status = new_status
        if tracking_number:
            po.tracking_number = tracking_number
        if status_description:
            po.status_description = status_description
        po.save()

        return {
            "success": True,
            "po_id": po.id,
            "code": po.code,
            "old_status": old_status,
            "new_status": new_status,
            "message": f"PO {po.code} status updated: {old_status} → {new_status}",
        }


# =============================================================================
# SUGGEST VENDOR TYPE AND LIST VENDORS
# =============================================================================


class SuggestVendorTypeAndListInput(BaseModel):
    purchase_description: str = Field(
        description="What user wants to purchase (e.g., 't-shirts', 'embroidered hoodies', 'screen printing services')"
    )
    limit: int = Field(default=5, description="Max vendors to return")


class SuggestVendorTypeAndListTool(BaseTool):
    """
    Analyze what user wants to purchase, suggest appropriate vendor type,
    and return top vendors of that type.

    Uses keyword matching to suggest:
    - 'product' for: apparel, clothing, t-shirt, hoodie, pants, fabric, material, stock, merchandise
    - 'service' for: printing, embroidery, decoration, screen print, dtg, sublimation, heat transfer, setup fee
    - 'other' for: other, misc, various

    Read-only.
    """

    name: str = "suggest_vendor_type_and_list"
    description: str = """
    Given a purchase description, suggest the appropriate vendor type (product/service/other)
    and list top vendors of that type. Use this first when user wants to create a PO but
    doesn't know what vendor type they need.
    """
    args_schema: Type[BaseModel] = SuggestVendorTypeAndListInput

    # Keyword mappings for vendor type suggestion
    PRODUCT_KEYWORDS: ClassVar[list[str]] = [
        "apparel", "clothing", "t-shirt", "tshirt", "hoodie", "sweatshirt",
        "pants", "shorts", "jacket", "coat", "fabric", "material",
        "stock", "merchandise", "garment", "shirt", "polo", "cap", "hat",
        "socks", "underwear", "uniform", "workwear", "activewear",
        "sportswear", "casual", "fashion", "textile", "cotton", "polyester",
    ]
    SERVICE_KEYWORDS: ClassVar[list[str]] = [
        "printing", "print", "embroidery", "embroider", "decoration",
        "decorate", "screen print", "screenprint", "dtg", "direct to garment",
        "sublimation", "heat transfer", "vinyl", "patch", "applique",
        "monogram", "personalize", "customize", "setup fee", "setupfee",
        "artwork", "graphic", "design", "digitizing", "vector",
    ]

    def _run(self, purchase_description: str = "", limit: int = 5) -> Dict[str, Any]:
        return self._suggest_sync(purchase_description, min(limit, 10))

    async def _arun(self, purchase_description: str = "", limit: int = 5) -> Dict[str, Any]:
        return await sync_to_async(self._suggest_sync)(purchase_description, min(limit, 10))

    def _suggest_sync(self, purchase_description: str, limit: int) -> Dict[str, Any]:
        from purchase_order.models.vendor import Vendor

        if not purchase_description:
            return {"error": "Please provide a purchase description"}

        desc_lower = purchase_description.lower()

        # Analyze keywords to determine vendor type
        matched_service = any(kw in desc_lower for kw in self.SERVICE_KEYWORDS)
        matched_product = any(kw in desc_lower for kw in self.PRODUCT_KEYWORDS)

        if matched_service and matched_product:
            # Both matched - default to service as it's more specific
            suggested_type = "service"
            reasoning = "Found both product and service keywords. Defaulting to 'service' as decoration/customization is usually the primary need."
        elif matched_service:
            suggested_type = "service"
            reasoning = f"Found service-related keywords: {[kw for kw in self.SERVICE_KEYWORDS if kw in desc_lower]}"
        elif matched_product:
            suggested_type = "product"
            reasoning = f"Found product-related keywords: {[kw for kw in self.PRODUCT_KEYWORDS if kw in desc_lower]}"
        else:
            # No matches - default to product (most common)
            suggested_type = "product"
            reasoning = "No specific keywords found. Defaulting to 'product' vendor (most common). You can search for 'service' type if you need services."

        # Search vendors of suggested type
        qs = Vendor.objects.filter(vendor_type=suggested_type).order_by("name")[:limit]

        vendors = []
        for v in qs:
            vendors.append({
                "id": v.id,
                "name": v.name,
                "vendor_type": v.vendor_type,
                "email": v.email or None,
            })

        if not vendors:
            return {
                "suggested_vendor_type": suggested_type,
                "reasoning": reasoning,
                "message": f"No {suggested_type} vendors found in system.",
                "vendors": [],
            }

        return {
            "suggested_vendor_type": suggested_type,
            "reasoning": reasoning,
            "showing": len(vendors),
            "vendors": vendors,
        }


# =============================================================================
# SEARCH VENDORS
# =============================================================================


class SearchVendorsInput(BaseModel):
    query: str = Field(default="", description="Search by vendor name, email, or phone")
    vendor_type: Optional[str] = Field(default=None, description="Filter by type: product, service, other")
    limit: int = Field(default=10, description="Max results")


class SearchVendorsTool(BaseTool):
    """Search vendors by name, email, or type. Read-only."""

    name: str = "search_vendors"
    description: str = """
    Search vendors by name, email, phone, or type (product/service/other).
    Read-only.
    """
    args_schema: Type[BaseModel] = SearchVendorsInput

    def _run(self, query: str = "", vendor_type: Optional[str] = None, limit: int = 10) -> Dict[str, Any]:
        return self._search_sync(query, vendor_type, min(limit, 30))

    async def _arun(self, query: str = "", vendor_type: Optional[str] = None, limit: int = 10) -> Dict[str, Any]:
        return await sync_to_async(self._search_sync)(query, vendor_type, min(limit, 30))

    def _search_sync(self, query: str, vendor_type: Optional[str], limit: int) -> Dict[str, Any]:
        from purchase_order.models.vendor import Vendor

        qs = Vendor.objects.all()
        if query:
            qs = qs.filter(
                Q(name__icontains=query)
                | Q(email__icontains=query)
                | Q(phone_number__icontains=query)
            )
        if vendor_type:
            qs = qs.filter(vendor_type=vendor_type)

        total = qs.count()
        results = []
        for v in qs.order_by("name")[:limit]:
            results.append({
                "id": v.id,
                "name": v.name,
                "email": v.email or None,
                "phone": v.phone_number or None,
                "vendor_type": v.vendor_type,
            })

        if not results:
            return {"message": "No vendors found.", "count": 0}

        return {"total_matches": total, "showing": len(results), "vendors": results}


# =============================================================================
# GET VENDOR DETAILS
# =============================================================================


class GetVendorDetailsInput(BaseModel):
    vendor_id: int = Field(description="ID of the vendor")


class GetVendorDetailsTool(BaseTool):
    """Get full vendor details with services and recent POs. Read-only."""

    name: str = "get_vendor_details"
    description: str = """
    Get full vendor details including services, pricing tiers, and recent POs.
    Read-only.
    """
    args_schema: Type[BaseModel] = GetVendorDetailsInput

    def _run(self, vendor_id: int) -> Dict[str, Any]:
        return self._get_sync(vendor_id)

    async def _arun(self, vendor_id: int) -> Dict[str, Any]:
        return await sync_to_async(self._get_sync)(vendor_id)

    def _get_sync(self, vendor_id: int) -> Dict[str, Any]:
        from purchase_order.models.vendor import Vendor

        try:
            vendor = Vendor.objects.get(id=vendor_id)
        except Vendor.DoesNotExist:
            return {"error": f"Vendor {vendor_id} not found"}

        services = []
        for svc in vendor.services.all()[:20]:
            pricing = []
            for p in svc.pricing.all()[:5]:
                pricing.append({
                    "min_qty": p.min_qty,
                    "max_qty": p.max_qty,
                    "price": float(p.price),
                    "price_type": p.price_type,
                })
            services.append({
                "id": svc.id,
                "name": svc.name,
                "description": svc.description or None,
                "pricing": pricing,
            })

        recent_pos = []
        for po in vendor.purchase_orders.order_by("-created_at")[:5]:
            recent_pos.append({
                "id": po.id,
                "code": po.code,
                "status": po.status,
                "order_date": str(po.order_date) if po.order_date else None,
            })

        return {
            "id": vendor.id,
            "name": vendor.name,
            "email": vendor.email or None,
            "phone": vendor.phone_number or None,
            "vendor_type": vendor.vendor_type,
            "website": vendor.website or None,
            "address": vendor.address or None,
            "notes": vendor.notes or None,
            "services": services,
            "recent_purchase_orders": recent_pos,
        }


# =============================================================================
# CREATE VENDOR
# =============================================================================


class CreateVendorInput(BaseModel):
    name: str = Field(description="Vendor name")
    vendor_type: str = Field(default="product", description="Type: product, service, other")
    email: Optional[str] = Field(default=None, description="Vendor email")
    phone_number: Optional[str] = Field(default=None, description="Vendor phone")
    website: Optional[str] = Field(default=None, description="Vendor website URL")
    address: Optional[str] = Field(default=None, description="Vendor address")
    notes: Optional[str] = Field(default=None, description="Internal notes")


class CreateVendorTool(BaseTool):
    """Create a new vendor. Requires HITL approval."""

    name: str = "create_vendor"
    description: str = """
    Create a new vendor with name, type, contact info.
    Returns created vendor details.
    """
    args_schema: Type[BaseModel] = CreateVendorInput

    def _run(self, **kwargs) -> Dict[str, Any]:
        return self._create_sync(**kwargs)

    async def _arun(self, **kwargs) -> Dict[str, Any]:
        return await sync_to_async(self._create_sync)(**kwargs)

    def _create_sync(
        self,
        name: str,
        vendor_type: str = "product",
        email: Optional[str] = None,
        phone_number: Optional[str] = None,
        website: Optional[str] = None,
        address: Optional[str] = None,
        notes: Optional[str] = None,
    ) -> Dict[str, Any]:
        from purchase_order.models.vendor import Vendor

        vendor = Vendor(
            name=name,
            vendor_type=vendor_type,
            email=email or "",
            phone_number=phone_number or "",
            website=website or "",
            address=address or "",
            notes=notes or "",
        )
        vendor.save()

        return {
            "success": True,
            "vendor_id": vendor.id,
            "name": vendor.name,
            "vendor_type": vendor.vendor_type,
            "message": f"Vendor '{vendor.name}' created successfully.",
        }


# =============================================================================
# GET VENDOR SERVICE PRICING
# =============================================================================


class GetVendorServicePricingInput(BaseModel):
    vendor_id: int = Field(description="Vendor ID")
    service_name: Optional[str] = Field(default=None, description="Filter by service name")


class GetVendorServicePricingTool(BaseTool):
    """Get pricing tiers for a vendor's services. Read-only."""

    name: str = "get_vendor_service_pricing"
    description: str = """
    Get pricing tiers for a vendor's services.
    Optionally filter by service name.
    Read-only.
    """
    args_schema: Type[BaseModel] = GetVendorServicePricingInput

    def _run(self, vendor_id: int, service_name: Optional[str] = None) -> Dict[str, Any]:
        return self._get_sync(vendor_id, service_name)

    async def _arun(self, vendor_id: int, service_name: Optional[str] = None) -> Dict[str, Any]:
        return await sync_to_async(self._get_sync)(vendor_id, service_name)

    def _get_sync(self, vendor_id: int, service_name: Optional[str]) -> Dict[str, Any]:
        from purchase_order.models.vendor import Vendor, VendorService

        try:
            vendor = Vendor.objects.get(id=vendor_id)
        except Vendor.DoesNotExist:
            return {"error": f"Vendor {vendor_id} not found"}

        qs = vendor.services.all()
        if service_name:
            qs = qs.filter(name__icontains=service_name)

        services = []
        for svc in qs[:20]:
            pricing = []
            for p in svc.pricing.order_by("min_qty").all():
                pricing.append({
                    "name": p.name,
                    "min_qty": p.min_qty,
                    "max_qty": p.max_qty,
                    "price": float(p.price),
                    "price_type": p.price_type,
                })
            services.append({
                "id": svc.id,
                "name": svc.name,
                "description": svc.description or None,
                "pricing_tiers": pricing,
            })

        if not services:
            return {"message": f"No services found for vendor '{vendor.name}'.", "count": 0}

        return {
            "vendor": vendor.name,
            "services_count": len(services),
            "services": services,
        }


# =============================================================================
# PREPOPULATE PURCHASE ORDER FROM TASK
# =============================================================================


class PrepopulatePurchaseOrderInput(BaseModel):
    task_id: int = Field(description="Task ID to pre-populate the PO draft from")


class PrepopulatePurchaseOrderTool(BaseTool):
    """
    Build a pre-populated PO draft from a task's linked customer order and project.

    Returns vendor suggestion, items (from CO), calculated due date with timeline
    warning, and ship-to fields. Read-only — does NOT create the PO.

    Use this BEFORE create_purchase_order so the user doesn't have to retype
    everything Bravo can already infer.
    """

    name: str = "prepopulate_purchase_order"
    description: str = (
        "Given a task_id, return a pre-populated PO draft (vendor, items, due date, "
        "ship-to, timeline warnings) inferred from the task's customer order, project, "
        "and vendor lead time. Use this first when creating a PO from a task."
    )
    args_schema: Type[BaseModel] = PrepopulatePurchaseOrderInput

    def _run(self, task_id: int) -> Dict[str, Any]:
        return self._build_sync(task_id)

    async def _arun(self, task_id: int) -> Dict[str, Any]:
        return await sync_to_async(self._build_sync)(task_id)

    def _build_sync(self, task_id: int) -> Dict[str, Any]:
        from project.models import Task
        from purchase_order.services.po_prepopulation import POPrePopulator

        try:
            task = (
                Task.objects.select_related("project", "customer_order")
                .get(id=task_id)
            )
        except Task.DoesNotExist:
            return {"error": f"Task {task_id} not found."}

        draft = POPrePopulator().build_po_draft(task)
        return {
            "task_id": task_id,
            "draft": draft,
            "note": (
                "Review the draft, then call create_purchase_order with the confirmed "
                "values. Surface any due_date_warning to the user before proceeding."
            ),
        }


# =============================================================================
# UPDATE PURCHASE ORDER FIELDS
# =============================================================================


class UpdatePurchaseOrderInput(BaseModel):
    po_id: int = Field(description="ID of the purchase order to update")
    due_date: Optional[str] = Field(default=None, description="New expected delivery date YYYY-MM-DD")
    message_to_vendor: Optional[str] = Field(default=None, description="Updated message/notes for the vendor")
    ship_via: Optional[str] = Field(default=None, description="Carrier/shipping method (e.g. UPS, FedEx)")
    tracking_number: Optional[str] = Field(default=None, description="Shipment tracking number")
    shipping_cost: Optional[float] = Field(default=None, description="Updated shipping cost")
    tax_amount: Optional[float] = Field(default=None, description="Updated tax amount")
    attn_to: Optional[str] = Field(default=None, description="Attention to (person name for blind shipping)")
    is_blind_shipping: Optional[bool] = Field(default=None, description="Enable/disable blind shipping")
    status_description: Optional[str] = Field(default=None, description="Status notes or shipment details")


class UpdatePurchaseOrderTool(BaseTool):
    """
    Update purchase order fields (shipping info, dates, costs, notes).
    Use update_purchase_order_status to change the PO status instead.
    Requires HITL approval.
    """

    name: str = "update_purchase_order"
    description: str = """
    Update purchase order fields: due date, message to vendor, ship via, tracking number,
    shipping cost, tax amount, attn_to, blind shipping toggle, or status notes.
    Does NOT change the PO status — use update_purchase_order_status for that.
    Requires HITL approval.
    """
    args_schema: Type[BaseModel] = UpdatePurchaseOrderInput

    def _run(self, **kwargs) -> Dict[str, Any]:
        return self._update_sync(**kwargs)

    async def _arun(self, **kwargs) -> Dict[str, Any]:
        return await sync_to_async(self._update_sync)(**kwargs)

    def _update_sync(
        self,
        po_id: int,
        due_date: Optional[str] = None,
        message_to_vendor: Optional[str] = None,
        ship_via: Optional[str] = None,
        tracking_number: Optional[str] = None,
        shipping_cost: Optional[float] = None,
        tax_amount: Optional[float] = None,
        attn_to: Optional[str] = None,
        is_blind_shipping: Optional[bool] = None,
        status_description: Optional[str] = None,
    ) -> Dict[str, Any]:
        from purchase_order.models import Order
        from datetime import date as date_type

        try:
            po = Order.objects.select_related("vendor").get(id=po_id)
        except Order.DoesNotExist:
            return {"error": f"Purchase order {po_id} not found"}

        updated_fields = []

        if due_date is not None:
            try:
                po.due_date = date_type.fromisoformat(due_date)
                updated_fields.append("due_date")
            except ValueError:
                return {"error": f"Invalid due_date format: {due_date}. Use YYYY-MM-DD."}
        if message_to_vendor is not None:
            po.message_to_vendor = message_to_vendor
            updated_fields.append("message_to_vendor")
        if ship_via is not None:
            po.ship_via = ship_via
            updated_fields.append("ship_via")
        if tracking_number is not None:
            po.tracking_number = tracking_number
            updated_fields.append("tracking_number")
        if shipping_cost is not None:
            po.shipping_cost = shipping_cost
            updated_fields.append("shipping_cost")
        if tax_amount is not None:
            po.tax_amount = tax_amount
            updated_fields.append("tax_amount")
        if attn_to is not None:
            po.attn_to = attn_to
            updated_fields.append("attn_to")
        if is_blind_shipping is not None:
            po.is_blind_shipping = is_blind_shipping
            updated_fields.append("is_blind_shipping")
        if status_description is not None:
            po.status_description = status_description
            updated_fields.append("status_description")

        if not updated_fields:
            return {"error": "No fields provided to update."}

        po.save(update_fields=updated_fields)

        return {
            "success": True,
            "po_id": po.id,
            "code": po.code,
            "vendor": po.vendor.name,
            "updated_fields": updated_fields,
            "message": f"PO {po.code} updated: {', '.join(updated_fields)}",
        }


# =============================================================================
# RECEIVE SHIPMENT
# =============================================================================


class ReceiveShipmentInput(BaseModel):
    po_id: int = Field(description="ID of the purchase order being received")
    items_received: List[Dict[str, Any]] = Field(
        description="Items to receive: [{order_item_id, quantity_received}]. "
                    "Use get_purchase_order_details to get order_item_id values first."
    )


class ReceiveShipmentTool(BaseTool):
    """
    Record received inventory for a purchase order.
    Updates each order item's received_quantity and creates stock movements.
    Requires HITL approval.
    """

    name: str = "receive_shipment_po"
    description: str = """
    Mark items as received on a purchase order. Provide the order_item_id and
    quantity_received for each item. Get order_item_id values from get_purchase_order_details.
    Updates received_quantity and creates inventory stock movements (shipment_in).
    Requires HITL approval.
    """
    args_schema: Type[BaseModel] = ReceiveShipmentInput

    def _run(self, **kwargs) -> Dict[str, Any]:
        return self._receive_sync(**kwargs)

    async def _arun(self, **kwargs) -> Dict[str, Any]:
        return await sync_to_async(self._receive_sync)(**kwargs)

    def _receive_sync(
        self,
        po_id: int,
        items_received: List[Dict[str, Any]],
    ) -> Dict[str, Any]:
        from purchase_order.models import Order, OrderItem
        from django.db import transaction

        try:
            po = Order.objects.select_related("vendor").get(id=po_id)
        except Order.DoesNotExist:
            return {"error": f"Purchase order {po_id} not found"}

        if not items_received:
            return {"error": "items_received cannot be empty"}

        results = []
        errors = []

        try:
            with transaction.atomic():
                for item_data in items_received:
                    order_item_id = item_data.get("order_item_id")
                    qty = item_data.get("quantity_received", 0)

                    if not order_item_id:
                        errors.append("Missing order_item_id in one of the entries")
                        continue
                    if qty <= 0:
                        errors.append(f"quantity_received must be > 0 for item {order_item_id}")
                        continue

                    try:
                        oi = OrderItem.objects.select_related("product").get(id=order_item_id, order=po)
                    except OrderItem.DoesNotExist:
                        errors.append(f"Order item {order_item_id} not found on PO {po_id}")
                        continue

                    remaining = oi.quantity - oi.received_quantity
                    if qty > remaining:
                        errors.append(
                            f"Cannot receive {qty} of '{oi.product.name}' — "
                            f"only {remaining} remaining (ordered {oi.quantity}, received {oi.received_quantity})"
                        )
                        continue

                    oi.received_quantity += qty
                    oi.save(update_fields=["received_quantity"])
                    results.append({
                        "order_item_id": oi.id,
                        "product": oi.product.name,
                        "quantity_received": qty,
                        "total_received": oi.received_quantity,
                        "ordered": oi.quantity,
                        "fully_received": oi.received_quantity >= oi.quantity,
                    })
        except Exception as e:
            return {"error": f"Failed to record shipment: {str(e)}"}

        if not results and errors:
            return {"error": "; ".join(errors)}

        return {
            "success": True,
            "po_id": po.id,
            "code": po.code,
            "vendor": po.vendor.name,
            "items_received": results,
            "errors": errors if errors else None,
            "all_fully_received": po.is_order_items_fully_received,
            "message": f"Recorded receipt of {len(results)} item(s) on PO {po.code}.",
        }


# =============================================================================
# ADD VENDOR SERVICE TO PURCHASE ORDER
# =============================================================================


class AddVendorServiceToPOInput(BaseModel):
    po_id: int = Field(description="ID of the purchase order")
    vendor_service_id: int = Field(description="ID of the VendorService to add")
    project_id: int = Field(description="ID of the project this service is for")
    rate: float = Field(description="Price per unit for this service")
    quantity: int = Field(default=1, description="Quantity of the service")
    amount: Optional[float] = Field(
        default=None,
        description="Line total. Auto-calculated as rate × quantity if omitted.",
    )
    description: Optional[str] = Field(
        default=None,
        description="Additional notes/description for the vendor about this service",
    )
    customer_order_id: Optional[int] = Field(
        default=None,
        description="Client order ID to link this service to (optional)",
    )
    client_order_item_id: Optional[int] = Field(
        default=None,
        description="Specific client order line item ID to link this service to (optional)",
    )


class AddVendorServiceToPOTool(BaseTool):
    """
    Add a vendor service line item to an existing purchase order.
    Use get_vendor_service_pricing to look up available services and their rates first.
    Requires HITL approval.
    """

    name: str = "add_vendor_service_to_po"
    description: str = """
    Add a vendor service (e.g. embroidery, screen printing, digitizing) as a line item to a PO.
    Use get_vendor_service_pricing to find the right vendor_service_id and suggested rate.
    Each service line is linked to a project. amount defaults to rate × quantity.
    Requires HITL approval.
    """
    args_schema: Type[BaseModel] = AddVendorServiceToPOInput

    def _run(self, **kwargs) -> Dict[str, Any]:
        return self._add_sync(**kwargs)

    async def _arun(self, **kwargs) -> Dict[str, Any]:
        return await sync_to_async(self._add_sync)(**kwargs)

    def _add_sync(
        self,
        po_id: int,
        vendor_service_id: int,
        project_id: int,
        rate: float,
        quantity: int = 1,
        amount: Optional[float] = None,
        description: Optional[str] = None,
        customer_order_id: Optional[int] = None,
        client_order_item_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        from purchase_order.models import Order
        from purchase_order.models.order import OrderVendorService
        from purchase_order.models.vendor import VendorService
        from project.models import Project
        from django.db import transaction

        try:
            po = Order.objects.select_related("vendor").get(id=po_id)
        except Order.DoesNotExist:
            return {"error": f"Purchase order {po_id} not found"}

        try:
            vendor_service = VendorService.objects.select_related("vendor").get(id=vendor_service_id)
        except VendorService.DoesNotExist:
            return {"error": f"Vendor service {vendor_service_id} not found"}

        try:
            project = Project.objects.get(id=project_id)
        except Project.DoesNotExist:
            return {"error": f"Project {project_id} not found"}

        calculated_amount = amount if amount is not None else round(rate * quantity, 2)

        customer_order = None
        if customer_order_id:
            try:
                from client.models import Order as ClientOrder
                customer_order = ClientOrder.objects.get(id=customer_order_id)
            except Exception:
                pass

        client_order_item = None
        if client_order_item_id:
            try:
                from client.models import OrderItem as ClientOrderItem
                client_order_item = ClientOrderItem.objects.get(id=client_order_item_id)
            except Exception:
                pass

        try:
            with transaction.atomic():
                ovs = OrderVendorService(
                    order=po,
                    vendor_service=vendor_service,
                    project=project,
                    description=description or "",
                    rate=rate,
                    quantity=quantity,
                    amount=calculated_amount,
                    customer_order=customer_order,
                    client_order_item=client_order_item,
                )
                ovs.save()

            return {
                "success": True,
                "po_id": po.id,
                "code": po.code,
                "vendor_service_line_id": ovs.id,
                "service_name": vendor_service.name,
                "project": project.name,
                "rate": float(ovs.rate),
                "quantity": ovs.quantity,
                "amount": float(ovs.amount),
                "message": f"Added '{vendor_service.name}' service to PO {po.code} for project '{project.name}'.",
            }
        except Exception as e:
            return {"error": f"Failed to add vendor service: {str(e)}"}


# =============================================================================
# PROCESS PO EMAIL FOR TRACKING
# =============================================================================


class ProcessPOEmailForTrackingInput(BaseModel):
    email_id: int = Field(description="GmailEmail ID to check for PO status updates")


class ProcessPOEmailForTrackingTool(BaseTool):
    """
    Check if an email contains a vendor PO status update and apply it.
    Runs the full PO tracking pipeline: vendor verification, PO extraction,
    PO matching, and automatic status update.
    """

    name: str = "process_po_email_for_tracking"
    description: str = """
    Check if an email from a vendor contains a PO status update (e.g. 'your order has shipped',
    'order delivered', 'order accepted'). Auto-updates the PO status if a valid update is detected.
    Use when user asks to check if a specific email updates any purchase order statuses.
    """
    args_schema: Type[BaseModel] = ProcessPOEmailForTrackingInput

    def _run(self, email_id: int) -> Dict[str, Any]:
        return self._process_sync(email_id)

    async def _arun(self, email_id: int) -> Dict[str, Any]:
        return await sync_to_async(self._process_sync)(email_id)

    def _process_sync(self, email_id: int) -> Dict[str, Any]:
        from integration.models import GmailEmail
        from purchase_order.services.po_tracking import POTrackingService

        try:
            email = GmailEmail.objects.get(id=email_id, is_active=True)
        except GmailEmail.DoesNotExist:
            return {"error": f"Email with ID {email_id} not found"}

        try:
            result = POTrackingService().process_email(email)
            return result
        except Exception as e:
            return {"error": f"PO tracking failed: {str(e)}"}
