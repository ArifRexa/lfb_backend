"""
Purchase Order Management Tools for AI Agents.

Provides tools for:
- Searching and viewing purchase orders
- Creating purchase orders
- Updating PO status
- Receiving shipments
- Vendor search and details
"""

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
    vendor_id: int = Field(description="ID of the vendor")
    order_date: str = Field(description="Order date YYYY-MM-DD")
    due_date: Optional[str] = Field(default=None, description="Expected delivery date YYYY-MM-DD")
    message_to_vendor: str = Field(default="", description="Message or notes for the vendor")
    items: List[Dict[str, Any]] = Field(
        default_factory=list,
        description="Items: [{product_id, quantity, unit_cost, color (optional)}]",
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
        vendor_id: int,
        order_date: str,
        due_date: Optional[str] = None,
        message_to_vendor: str = "",
        items: List[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        from purchase_order.models import Order, OrderItem
        from purchase_order.models.vendor import Vendor
        from inventory.models import Product
        from datetime import date as date_type
        from django.db import transaction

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

        try:
            with transaction.atomic():
                po = Order(
                    vendor=vendor,
                    order_date=parsed_order_date,
                    due_date=parsed_due_date,
                    message_to_vendor=message_to_vendor,
                    code=Order.generate_code(),
                )
                po.save()

                created_items = []
                for item_data in (items or []):
                    product_id = item_data.get("product_id")
                    if not product_id:
                        continue
                    try:
                        product = Product.objects.get(id=product_id)
                    except Product.DoesNotExist:
                        continue

                    oi = OrderItem(
                        order=po,
                        product=product,
                        quantity=item_data.get("quantity", 1),
                        unit_cost=item_data.get("unit_cost"),
                        color=item_data.get("color", ""),
                    )
                    oi.save()
                    created_items.append({
                        "product": product.name,
                        "quantity": oi.quantity,
                        "unit_cost": float(oi.unit_cost) if oi.unit_cost else None,
                    })

            return {
                "success": True,
                "po_id": po.id,
                "code": po.code,
                "vendor": vendor.name,
                "order_date": str(po.order_date),
                "items_count": len(created_items),
                "items": created_items,
                "message": f"Purchase order {po.code} created for {vendor.name}.",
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
