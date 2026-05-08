"""
Extension tools for inventory AI agent coverage.

Adds:
- CreateInventoryProductTool  — onboard a new Product
- UpdateProductPricingTool    — set unit_cost / unit_price
- UpdateProductReorderThresholdTool — set alert_on_quantity
- UpdateProductIsActiveTool   — soft-delete / restore a product
- CreateInventoryLocationTool — add a warehouse/location
- UpdateLocationIsActiveTool  — soft-delete / restore a location
- UpdateLocationOrderingTool  — change location display order

All writes are registered for HITL approval in ai_agents/hitl/config.py.
Hard deletes are intentionally not exposed — use the *_is_active tools instead
because Product and Location are referenced by orders, POs, shipments, and
stock movement history.
"""

from decimal import Decimal, InvalidOperation
from typing import Any, Dict, List, Optional, Type

from asgiref.sync import sync_to_async
from django.db import transaction
from django.db.models import Sum
from pydantic import BaseModel, Field
from langchain_core.tools import BaseTool

from inventory.models import Product, Location
from user.models import ClientUser
from purchase_order.models import Vendor


# ---------------------------------------------------------------------------
# Product: create
# ---------------------------------------------------------------------------


class CreateInventoryProductInput(BaseModel):
    name: str = Field(description="Product name")
    client_id: Optional[int] = Field(
        default=None, description="Owning ClientUser id (omit for non-client products)"
    )
    sku: Optional[str] = Field(default="", description="SKU")
    parent_id: Optional[int] = Field(
        default=None, description="Parent product id if this is a variant"
    )
    category: Optional[str] = Field(default="", description="Category")
    brand: Optional[str] = Field(default="", description="Brand")
    supplier_id: Optional[int] = Field(
        default=None, description="Vendor (supplier) id"
    )
    unit_cost: Optional[float] = Field(default=None, description="Cost per unit")
    unit_price: Optional[float] = Field(default=None, description="Selling price per unit")
    alert_on_quantity: Optional[int] = Field(
        default=None, description="Low-stock alert threshold"
    )


class CreateInventoryProductTool(BaseTool):
    name: str = "create_inventory_product"
    description: str = (
        "Create a new inventory Product (parent or variant). Requires approval."
    )
    args_schema: Type[BaseModel] = CreateInventoryProductInput

    def _run(
        self,
        name: str,
        client_id: Optional[int] = None,
        sku: str = "",
        parent_id: Optional[int] = None,
        category: str = "",
        brand: str = "",
        supplier_id: Optional[int] = None,
        unit_cost: Optional[float] = None,
        unit_price: Optional[float] = None,
        alert_on_quantity: Optional[int] = None,
    ) -> Dict[str, Any]:
        return self._sync(
            name, client_id, sku, parent_id, category, brand,
            supplier_id, unit_cost, unit_price, alert_on_quantity,
        )

    async def _arun(self, **kwargs) -> Dict[str, Any]:
        return await sync_to_async(self._sync)(**kwargs)

    def _sync(
        self,
        name: str,
        client_id: Optional[int],
        sku: str,
        parent_id: Optional[int],
        category: str,
        brand: str,
        supplier_id: Optional[int],
        unit_cost: Optional[float],
        unit_price: Optional[float],
        alert_on_quantity: Optional[int],
    ) -> Dict[str, Any]:
        client = None
        if client_id is not None:
            try:
                client = ClientUser.objects.get(id=client_id)
            except ClientUser.DoesNotExist:
                return {"error": f"ClientUser {client_id} not found"}

        parent = None
        if parent_id is not None:
            try:
                parent = Product.objects.get(id=parent_id)
            except Product.DoesNotExist:
                return {"error": f"Parent product {parent_id} not found"}

        supplier = None
        if supplier_id is not None:
            try:
                supplier = Vendor.objects.get(id=supplier_id)
            except Vendor.DoesNotExist:
                return {"error": f"Supplier (Vendor) {supplier_id} not found"}

        def _dec(v):
            if v is None:
                return None
            try:
                return Decimal(str(v))
            except (InvalidOperation, TypeError):
                return "INVALID"

        cost = _dec(unit_cost)
        price = _dec(unit_price)
        if cost == "INVALID":
            return {"error": f"Invalid unit_cost: {unit_cost}"}
        if price == "INVALID":
            return {"error": f"Invalid unit_price: {unit_price}"}

        with transaction.atomic():
            product = Product.objects.create(
                name=name,
                client=client,
                sku=sku or "",
                parent=parent,
                category=category or "",
                brand=brand or "",
                supplier=supplier,
                unit_cost=cost,
                unit_price=price,
                alert_on_quantity=alert_on_quantity,
            )

        return {
            "success": True,
            "id": product.id,
            "name": product.name,
            "sku": product.sku or None,
            "is_variant": product.parent_id is not None,
            "client_id": product.client_id,
            "supplier_id": product.supplier_id,
            "unit_cost": str(product.unit_cost) if product.unit_cost is not None else None,
            "unit_price": str(product.unit_price) if product.unit_price is not None else None,
            "alert_on_quantity": product.alert_on_quantity,
        }


# ---------------------------------------------------------------------------
# Product: pricing
# ---------------------------------------------------------------------------


class UpdateProductPricingInput(BaseModel):
    product_id: int = Field(description="Product id")
    unit_cost: Optional[float] = Field(default=None, description="New cost per unit")
    unit_price: Optional[float] = Field(default=None, description="New selling price per unit")


class UpdateProductPricingTool(BaseTool):
    name: str = "update_product_pricing"
    description: str = (
        "Update a Product's unit_cost and/or unit_price. Requires approval."
    )
    args_schema: Type[BaseModel] = UpdateProductPricingInput

    def _run(
        self,
        product_id: int,
        unit_cost: Optional[float] = None,
        unit_price: Optional[float] = None,
    ) -> Dict[str, Any]:
        return self._sync(product_id, unit_cost, unit_price)

    async def _arun(
        self,
        product_id: int,
        unit_cost: Optional[float] = None,
        unit_price: Optional[float] = None,
    ) -> Dict[str, Any]:
        return await sync_to_async(self._sync)(product_id, unit_cost, unit_price)

    def _sync(
        self,
        product_id: int,
        unit_cost: Optional[float],
        unit_price: Optional[float],
    ) -> Dict[str, Any]:
        if unit_cost is None and unit_price is None:
            return {"error": "Provide unit_cost and/or unit_price"}
        try:
            product = Product.objects.get(id=product_id)
        except Product.DoesNotExist:
            return {"error": f"Product {product_id} not found"}

        update_fields = []
        if unit_cost is not None:
            try:
                product.unit_cost = Decimal(str(unit_cost))
            except (InvalidOperation, TypeError):
                return {"error": f"Invalid unit_cost: {unit_cost}"}
            update_fields.append("unit_cost")

        if unit_price is not None:
            try:
                product.unit_price = Decimal(str(unit_price))
            except (InvalidOperation, TypeError):
                return {"error": f"Invalid unit_price: {unit_price}"}
            update_fields.append("unit_price")

        product.save(update_fields=update_fields)
        return {
            "success": True,
            "product_id": product.id,
            "product_name": product.name,
            "updated_fields": update_fields,
            "unit_cost": str(product.unit_cost) if product.unit_cost is not None else None,
            "unit_price": str(product.unit_price) if product.unit_price is not None else None,
        }


# ---------------------------------------------------------------------------
# Product: reorder threshold
# ---------------------------------------------------------------------------


class UpdateProductReorderThresholdInput(BaseModel):
    product_id: int = Field(description="Product id")
    alert_on_quantity: Optional[int] = Field(
        default=None,
        description="New reorder threshold. Pass null to clear the alert.",
    )


class UpdateProductReorderThresholdTool(BaseTool):
    name: str = "update_product_reorder_threshold"
    description: str = (
        "Set (or clear) a Product's low-stock alert_on_quantity. Requires approval."
    )
    args_schema: Type[BaseModel] = UpdateProductReorderThresholdInput

    def _run(
        self, product_id: int, alert_on_quantity: Optional[int] = None
    ) -> Dict[str, Any]:
        return self._sync(product_id, alert_on_quantity)

    async def _arun(
        self, product_id: int, alert_on_quantity: Optional[int] = None
    ) -> Dict[str, Any]:
        return await sync_to_async(self._sync)(product_id, alert_on_quantity)

    def _sync(
        self, product_id: int, alert_on_quantity: Optional[int]
    ) -> Dict[str, Any]:
        try:
            product = Product.objects.get(id=product_id)
        except Product.DoesNotExist:
            return {"error": f"Product {product_id} not found"}

        if alert_on_quantity is not None and int(alert_on_quantity) < 0:
            return {"error": "alert_on_quantity cannot be negative"}

        old = product.alert_on_quantity
        product.alert_on_quantity = (
            None if alert_on_quantity is None else int(alert_on_quantity)
        )
        product.save(update_fields=["alert_on_quantity"])
        return {
            "success": True,
            "product_id": product.id,
            "product_name": product.name,
            "old_alert_on_quantity": old,
            "new_alert_on_quantity": product.alert_on_quantity,
        }


# ---------------------------------------------------------------------------
# Product / Location: soft-delete via is_active
# ---------------------------------------------------------------------------


class ToggleIsActiveInput(BaseModel):
    id: int = Field(description="Object id")
    is_active: bool = Field(
        description="True to activate (restore), False to deactivate (soft-delete)"
    )


class UpdateProductIsActiveTool(BaseTool):
    name: str = "update_product_is_active"
    description: str = (
        "Activate or deactivate a Product (soft-delete). "
        "Deactivated products are hidden from search; historical references remain. "
        "Requires approval."
    )
    args_schema: Type[BaseModel] = ToggleIsActiveInput

    def _run(self, id: int, is_active: bool) -> Dict[str, Any]:
        return self._sync(id, is_active)

    async def _arun(self, id: int, is_active: bool) -> Dict[str, Any]:
        return await sync_to_async(self._sync)(id, is_active)

    def _sync(self, id: int, is_active: bool) -> Dict[str, Any]:
        try:
            product = Product.objects.get(id=id)
        except Product.DoesNotExist:
            return {"error": f"Product {id} not found"}
        old = product.is_active
        product.is_active = bool(is_active)
        product.save(update_fields=["is_active"])
        return {
            "success": True,
            "product_id": product.id,
            "product_name": product.name,
            "old_is_active": old,
            "new_is_active": product.is_active,
        }


class UpdateLocationIsActiveTool(BaseTool):
    name: str = "update_location_is_active"
    description: str = (
        "Activate or deactivate a Location (soft-delete). Requires approval."
    )
    args_schema: Type[BaseModel] = ToggleIsActiveInput

    def _run(self, id: int, is_active: bool) -> Dict[str, Any]:
        return self._sync(id, is_active)

    async def _arun(self, id: int, is_active: bool) -> Dict[str, Any]:
        return await sync_to_async(self._sync)(id, is_active)

    def _sync(self, id: int, is_active: bool) -> Dict[str, Any]:
        try:
            loc = Location.objects.get(id=id)
        except Location.DoesNotExist:
            return {"error": f"Location {id} not found"}
        old = loc.is_active
        loc.is_active = bool(is_active)
        loc.save(update_fields=["is_active"])
        return {
            "success": True,
            "location_id": loc.id,
            "location_name": loc.name,
            "old_is_active": old,
            "new_is_active": loc.is_active,
        }


# ---------------------------------------------------------------------------
# Location: create / ordering
# ---------------------------------------------------------------------------


class CreateInventoryLocationInput(BaseModel):
    name: str = Field(description="Unique location name (e.g., 'Warehouse A')")
    ordering: Optional[int] = Field(
        default=None,
        description="Display ordering (positive int). Auto-assigned if omitted.",
    )


class CreateInventoryLocationTool(BaseTool):
    name: str = "create_inventory_location"
    description: str = (
        "Create a new inventory Location (warehouse/storage). Requires approval."
    )
    args_schema: Type[BaseModel] = CreateInventoryLocationInput

    def _run(self, name: str, ordering: Optional[int] = None) -> Dict[str, Any]:
        return self._sync(name, ordering)

    async def _arun(self, name: str, ordering: Optional[int] = None) -> Dict[str, Any]:
        return await sync_to_async(self._sync)(name, ordering)

    def _sync(self, name: str, ordering: Optional[int]) -> Dict[str, Any]:
        if not name or not name.strip():
            return {"error": "name is required"}
        if Location.objects.filter(name__iexact=name.strip()).exists():
            return {"error": f"Location with name '{name}' already exists"}

        loc = Location.objects.create(
            name=name.strip(), ordering=int(ordering) if ordering else 0
        )
        return {
            "success": True,
            "location_id": loc.id,
            "name": loc.name,
            "ordering": loc.ordering,
        }


class UpdateLocationOrderingInput(BaseModel):
    location_id: int = Field(description="Location id")
    ordering: int = Field(description="New display ordering index (>= 0)")


class UpdateLocationOrderingTool(BaseTool):
    name: str = "update_location_ordering"
    description: str = (
        "Set a Location's display ordering index. Requires approval."
    )
    args_schema: Type[BaseModel] = UpdateLocationOrderingInput

    def _run(self, location_id: int, ordering: int) -> Dict[str, Any]:
        return self._sync(location_id, ordering)

    async def _arun(self, location_id: int, ordering: int) -> Dict[str, Any]:
        return await sync_to_async(self._sync)(location_id, ordering)

    def _sync(self, location_id: int, ordering: int) -> Dict[str, Any]:
        if int(ordering) < 0:
            return {"error": "ordering must be >= 0"}
        try:
            loc = Location.objects.get(id=location_id)
        except Location.DoesNotExist:
            return {"error": f"Location {location_id} not found"}
        old = loc.ordering
        loc.ordering = int(ordering)
        loc.save(update_fields=["ordering"])
        return {
            "success": True,
            "location_id": loc.id,
            "name": loc.name,
            "old_ordering": old,
            "new_ordering": loc.ordering,
        }


# ---------------------------------------------------------------------------
# Product: update core fields
# ---------------------------------------------------------------------------


class UpdateProductInput(BaseModel):
    product_id: int = Field(description="Product id to update")
    name: Optional[str] = Field(default=None, description="Product name")
    sku: Optional[str] = Field(default=None, description="Product SKU")
    category: Optional[str] = Field(default=None, description="Product category")
    brand: Optional[str] = Field(default=None, description="Product brand")
    supplier_id: Optional[int] = Field(default=None, description="Supplier (vendor) id")
    additional_info: Optional[dict] = Field(default=None, description="Additional info JSON")
    storefront_url: Optional[str] = Field(default=None, description="Storefront product URL")


class UpdateProductTool(BaseTool):
    name: str = "update_product"
    description: str = (
        "Update a Product's core fields: name, sku, category, brand, supplier, additional_info, storefront_url. "
        "Use create_inventory_product for new products. Requires approval."
    )
    args_schema: Type[BaseModel] = UpdateProductInput

    def _run(
        self,
        product_id: int,
        name: Optional[str] = None,
        sku: Optional[str] = None,
        category: Optional[str] = None,
        brand: Optional[str] = None,
        supplier_id: Optional[int] = None,
        additional_info: Optional[dict] = None,
        storefront_url: Optional[str] = None,
    ) -> Dict[str, Any]:
        return self._sync(
            product_id, name, sku, category, brand, supplier_id, additional_info, storefront_url
        )

    async def _arun(self, **kwargs) -> Dict[str, Any]:
        return await sync_to_async(self._sync)(**kwargs)

    def _sync(
        self,
        product_id: int,
        name: Optional[str],
        sku: Optional[str],
        category: Optional[str],
        brand: Optional[str],
        supplier_id: Optional[int],
        additional_info: Optional[dict],
        storefront_url: Optional[str],
    ) -> Dict[str, Any]:
        try:
            product = Product.objects.get(id=product_id)
        except Product.DoesNotExist:
            return {"error": f"Product {product_id} not found"}

        supplier = None
        if supplier_id is not None:
            try:
                supplier = Vendor.objects.get(id=supplier_id)
            except Vendor.DoesNotExist:
                return {"error": f"Supplier (Vendor) {supplier_id} not found"}

        update_fields = []
        if name is not None:
            product.name = name
            update_fields.append("name")
        if sku is not None:
            product.sku = sku
            update_fields.append("sku")
        if category is not None:
            product.category = category
            update_fields.append("category")
        if brand is not None:
            product.brand = brand
            update_fields.append("brand")
        if supplier_id is not None:
            product.supplier = supplier
            update_fields.append("supplier")
        if additional_info is not None:
            product.additional_info = additional_info
            update_fields.append("additional_info")
        if storefront_url is not None:
            product.storefront_url = storefront_url
            update_fields.append("storefront_url")

        if not update_fields:
            return {"error": "No fields to update"}

        product.save(update_fields=update_fields)
        return {
            "success": True,
            "product_id": product.id,
            "product_name": product.name,
            "updated_fields": update_fields,
        }


# ---------------------------------------------------------------------------
# Product Variant: add to existing product
# ---------------------------------------------------------------------------


class VariantInput(BaseModel):
    name: str = Field(description="Variant name (e.g., 'Small', 'Medium')")
    sku: Optional[str] = Field(default="", description="Variant SKU")
    unit_cost: Optional[float] = Field(default=None, description="Cost per unit")
    unit_price: Optional[float] = Field(default=None, description="Selling price per unit")
    colors: Optional[List[str]] = Field(default=None, description="List of colors")
    quantity_delta: Optional[int] = Field(
        default=None,
        description="Initial stock quantity (positive adds stock). Use with location_id."
    )
    location_id: Optional[int] = Field(
        default=None,
        description="Location ID for initial stock. Required if quantity_delta is provided."
    )


class AddVariantToProductInput(BaseModel):
    parent_product_id: int = Field(description="Parent product ID to add variant to")
    name: str = Field(description="Variant name (e.g., 'Small', 'Medium', 'Blue')")
    sku: Optional[str] = Field(default="", description="Variant SKU")
    unit_cost: Optional[float] = Field(default=None, description="Cost per unit")
    unit_price: Optional[float] = Field(default=None, description="Selling price per unit")
    colors: Optional[List[str]] = Field(default=None, description="List of colors")
    quantity_delta: Optional[int] = Field(
        default=None,
        description="Initial stock quantity (positive adds stock). Requires location_id."
    )
    location_id: Optional[int] = Field(
        default=None,
        description="Location ID for initial stock. Required if quantity_delta is provided."
    )


class AddVariantToProductTool(BaseTool):
    name: str = "add_variant_to_product"
    description: str = (
        "Add a variant to an existing parent product. "
        "Optionally set initial stock with quantity_delta and location_id. Requires approval."
    )
    args_schema: Type[BaseModel] = AddVariantToProductInput

    def _run(
        self,
        parent_product_id: int,
        name: str,
        sku: str = "",
        unit_cost: Optional[float] = None,
        unit_price: Optional[float] = None,
        colors: Optional[List[str]] = None,
        quantity_delta: Optional[int] = None,
        location_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        return self._sync(
            parent_product_id, name, sku, unit_cost, unit_price, colors, quantity_delta, location_id
        )

    async def _arun(self, **kwargs) -> Dict[str, Any]:
        return await sync_to_async(self._sync)(**kwargs)

    def _sync(
        self,
        parent_product_id: int,
        name: str,
        sku: str,
        unit_cost: Optional[float],
        unit_price: Optional[float],
        colors: Optional[List[str]],
        quantity_delta: Optional[int],
        location_id: Optional[int],
    ) -> Dict[str, Any]:
        from inventory.models import StockMovement, InventoryLocation as InvLoc, Location

        try:
            parent = Product.objects.get(id=parent_product_id, parent__isnull=True)
        except Product.DoesNotExist:
            return {"error": f"Parent product {parent_product_id} not found"}

        if quantity_delta is not None and location_id is None:
            return {"error": "location_id is required when quantity_delta is provided"}

        location = None
        if location_id is not None:
            try:
                location = Location.objects.get(id=location_id)
            except Location.DoesNotExist:
                return {"error": f"Location {location_id} not found"}

        def _dec(v):
            if v is None:
                return None
            try:
                return Decimal(str(v))
            except (InvalidOperation, TypeError):
                return "INVALID"

        cost = _dec(unit_cost)
        price = _dec(unit_price)
        if cost == "INVALID":
            return {"error": f"Invalid unit_cost: {unit_cost}"}
        if price == "INVALID":
            return {"error": f"Invalid unit_price: {unit_price}"}

        with transaction.atomic():
            variant = Product.objects.create(
                name=name,
                client=parent.client,
                sku=sku or "",
                parent=parent,
                category=parent.category,
                brand=parent.brand,
                supplier=parent.supplier,
                unit_cost=cost,
                unit_price=price,
                colors=colors or [],
            )

            if quantity_delta is not None and location is not None:
                current_qty = variant.inventory_locations.aggregate(t=Sum("quantity"))["t"] or 0
                movement = StockMovement(
                    product=variant,
                    movement_type="adjustment",
                    quantity_delta=quantity_delta,
                    quantity_before=current_qty,
                    note="Initial stock from variant creation",
                    source="manual",
                )
                movement.location_changes = [
                    InvLoc(
                        product=variant,
                        location=location,
                        quantity_delta=quantity_delta,
                    )
                ]
                movement.save()

        return {
            "success": True,
            "id": variant.id,
            "name": variant.name,
            "sku": variant.sku or None,
            "parent_product_id": parent.id,
            "unit_cost": str(variant.unit_cost) if variant.unit_cost is not None else None,
            "unit_price": str(variant.unit_price) if variant.unit_price is not None else None,
            "quantity_added": quantity_delta,
        }


# ---------------------------------------------------------------------------
# Create product with variants and initial stock
# ---------------------------------------------------------------------------


class ProductVariantStockInput(BaseModel):
    name: str = Field(description="Variant name (e.g., 'Small', 'Medium')")
    sku: Optional[str] = Field(default="", description="Variant SKU")
    unit_cost: Optional[float] = Field(default=None, description="Cost per unit")
    unit_price: Optional[float] = Field(default=None, description="Selling price per unit")
    colors: Optional[List[str]] = Field(default=None, description="List of colors")
    quantity_delta: int = Field(description="Initial stock quantity (positive adds stock)")
    location_id: int = Field(description="Location ID for initial stock")


class CreateInventoryProductWithStockInput(BaseModel):
    name: str = Field(description="Product name")
    client_id: Optional[int] = Field(default=None, description="Owning ClientUser id")
    sku: Optional[str] = Field(default="", description="SKU")
    category: Optional[str] = Field(default="", description="Category")
    brand: Optional[str] = Field(default="", description="Brand")
    supplier_id: Optional[int] = Field(default=None, description="Vendor (supplier) id")
    unit_cost: Optional[float] = Field(default=None, description="Cost per unit")
    unit_price: Optional[float] = Field(default=None, description="Selling price per unit")
    alert_on_quantity: Optional[int] = Field(default=None, description="Low-stock alert threshold")
    variants: Optional[List[ProductVariantStockInput]] = Field(
        default=None,
        description="List of variants with initial stock. If empty, creates a default variant."
    )


class CreateInventoryProductWithStockTool(BaseTool):
    name: str = "create_inventory_product_with_stock"
    description: str = (
        "Create a new inventory Product with variants and initial stock in one step. "
        "This is the preferred way to create products that need initial inventory. Requires approval."
    )
    args_schema: Type[BaseModel] = CreateInventoryProductWithStockInput

    def _run(
        self,
        name: str,
        client_id: Optional[int] = None,
        sku: str = "",
        category: str = "",
        brand: str = "",
        supplier_id: Optional[int] = None,
        unit_cost: Optional[float] = None,
        unit_price: Optional[float] = None,
        alert_on_quantity: Optional[int] = None,
        variants: Optional[List[dict]] = None,
    ) -> Dict[str, Any]:
        return self._sync(
            name, client_id, sku, category, brand, supplier_id, unit_cost, unit_price, alert_on_quantity, variants
        )

    async def _arun(self, **kwargs) -> Dict[str, Any]:
        return await sync_to_async(self._sync)(**kwargs)

    def _sync(
        self,
        name: str,
        client_id: Optional[int],
        sku: str,
        category: str,
        brand: str,
        supplier_id: Optional[int],
        unit_cost: Optional[float],
        unit_price: Optional[float],
        alert_on_quantity: Optional[int],
        variants: Optional[List[dict]],
    ) -> Dict[str, Any]:
        from inventory.models import StockMovement, InventoryLocation as InvLoc, Location

        client = None
        if client_id is not None:
            try:
                client = ClientUser.objects.get(id=client_id)
            except ClientUser.DoesNotExist:
                return {"error": f"ClientUser {client_id} not found"}

        supplier = None
        if supplier_id is not None:
            try:
                supplier = Vendor.objects.get(id=supplier_id)
            except Vendor.DoesNotExist:
                return {"error": f"Supplier (Vendor) {supplier_id} not found"}

        def _dec(v):
            if v is None:
                return None
            try:
                return Decimal(str(v))
            except (InvalidOperation, TypeError):
                return "INVALID"

        cost = _dec(unit_cost)
        price = _dec(unit_price)
        if cost == "INVALID":
            return {"error": f"Invalid unit_cost: {unit_cost}"}
        if price == "INVALID":
            return {"error": f"Invalid unit_price: {unit_price}"}

        with transaction.atomic():
            parent = Product.objects.create(
                name=name,
                client=client,
                sku=sku or "",
                parent=None,
                category=category or "",
                brand=brand or "",
                supplier=supplier,
                unit_cost=cost,
                unit_price=price,
                alert_on_quantity=alert_on_quantity,
            )

            created_variants = []

            variant_list = variants if variants else []
            if not variant_list:
                variant_list = [{
                    "name": "Default",
                    "sku": sku or "",
                    "unit_cost": unit_cost,
                    "unit_price": unit_price,
                    "quantity_delta": 0,
                    "location_id": None,
                }]

            for var in variant_list:
                var_name = var.get("name", "Default")
                var_sku = var.get("sku", "")
                var_cost = _dec(var.get("unit_cost"))
                var_price = _dec(var.get("unit_price"))
                var_colors = var.get("colors")
                var_qty_delta = var.get("quantity_delta", 0)
                var_loc_id = var.get("location_id")

                if var_cost == "INVALID":
                    return {"error": f"Invalid unit_cost for variant {var_name}: {var.get('unit_cost')}"}
                if var_price == "INVALID":
                    return {"error": f"Invalid unit_price for variant {var_name}: {var.get('unit_price')}"}

                variant = Product.objects.create(
                    name=var_name,
                    client=client,
                    sku=var_sku or "",
                    parent=parent,
                    category=parent.category,
                    brand=parent.brand,
                    supplier=parent.supplier,
                    unit_cost=var_cost,
                    unit_price=var_price,
                    colors=var_colors or [],
                )

                if var_qty_delta and var_loc_id:
                    try:
                        location = Location.objects.get(id=var_loc_id)
                    except Location.DoesNotExist:
                        return {"error": f"Location {var_loc_id} not found"}

                    current_qty = variant.inventory_locations.aggregate(t=Sum("quantity"))["t"] or 0
                    movement = StockMovement(
                        product=variant,
                        movement_type="adjustment",
                        quantity_delta=var_qty_delta,
                        quantity_before=current_qty,
                        note="Initial stock from product creation",
                        source="manual",
                    )
                    movement.location_changes = [
                        InvLoc(
                            product=variant,
                            location=location,
                            quantity_delta=var_qty_delta,
                        )
                    ]
                    movement.save()
                    variant._inventory_locations = movement.location_changes

                created_variants.append({
                    "id": variant.id,
                    "name": variant.name,
                    "sku": variant.sku,
                    "quantity": variant.quantity,
                })

        return {
            "success": True,
            "parent_product": {
                "id": parent.id,
                "name": parent.name,
                "sku": parent.sku or None,
            },
            "variants": created_variants,
        }
