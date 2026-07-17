"""
LangChain tools for inventory and product management.

Tools:
- SearchProductsTool (search_products) — fuzzy search for order management
- SearchInventoryProductsTool — broader product search for inventory agent
- GetInventoryProductDetailsTool — full product details with variants/locations
- GetInventorySummaryTool — summary stats
- GetLowStockProductsTool — low-stock alert list
- CreateStockMovementTool — adjust inventory (HITL required)
- GetStockMovementsTool — movement history
- SearchInventoryLocationsTool — list locations
"""
from typing import Any, Dict, List, Optional, Type
from pydantic import BaseModel, Field
from langchain_core.tools import BaseTool
from asgiref.sync import sync_to_async
from inventory.models import Product
from user.models import ClientUser
from django.db.models import Q, Sum
from difflib import SequenceMatcher


class SearchProductsInput(BaseModel):
    """Input schema for SearchProductsTool."""
    client_id: int = Field(description="ID of the client who owns the products")
    query: str = Field(description="Product name, SKU, or description to search for")
    category: Optional[str] = Field(default=None, description="Product category filter")
    limit: int = Field(default=10, description="Maximum number of results")


class SearchProductsTool(BaseTool):
    """
    Search for products by name, SKU, or category.
    Uses fuzzy matching to find products even with typos or partial names.
    IMPORTANT: If a product has variants (child products), this tool will search
    and return those variants. The agent should select the specific variant based
    on attributes mentioned in the email (size, color, etc.).
    """
    name: str = "search_products"
    description: str = """
    Search for products in the client's inventory.
    Use this when you need to match product mentions in emails to actual products.

    IMPORTANT - Product Variants:
    - Some products have variants (e.g., T-shirt with sizes S/M/L/XL)
    - Parent products have a 'parent_product' field that is null
    - Variant products have a 'parent_product' field pointing to the parent
    - When searching, you'll see both parent and variant products
    - If the email mentions specific attributes (size, color, etc.), select the matching variant
    - If no specific variant is mentioned, you can use the parent product

    Examples:
    - "T-shirt" will match "Gildan T-Shirt" (parent) and all its size variants
    - "T-shirt Large" will match the Large variant specifically
    - "mug" will match "Ceramic Mug", "Coffee Cup", etc.
    - SKU "TS-001" will match exactly

    Returns: List of matching products with ID, name, SKU, quantity, price, and parent info.
    """
    args_schema: Type[BaseModel] = SearchProductsInput

    def _run(
        self,
        client_id: int,
        query: str,
        category: Optional[str] = None,
        limit: int = 10
    ) -> Dict[str, Any]:
        """Synchronous execution"""
        return self._search_products_sync(client_id, query, category, limit)

    async def _arun(
        self,
        client_id: int,
        query: str,
        category: Optional[str] = None,
        limit: int = 10
    ) -> Dict[str, Any]:
        """Async execution"""
        return await sync_to_async(self._search_products_sync)(
            client_id, query, category, limit
        )

    def _search_products_sync(
        self,
        client_id: int,
        query: str,
        category: Optional[str] = None,
        limit: int = 10
    ) -> Dict[str, Any]:
        """Execute product search with fuzzy matching and variant support."""
        try:
            client = ClientUser.objects.get(id=client_id)

            # Build query filters
            filters = Q(client=client, is_active=True)

            if category:
                filters &= Q(category__icontains=category)

            # Try exact/substring match first
            products = Product.objects.filter(filters).filter(
                Q(name__icontains=query) |
                Q(sku__icontains=query) |
                Q(category__icontains=query)
            ).select_related('parent')

            # If no exact matches, try tokenized search (search for individual words)
            if not products.exists():
                # Split query into tokens and search for each significant word
                tokens = [t.strip().lower() for t in query.split() if len(t.strip()) > 2]

                if tokens:
                    # Build OR query for each token
                    token_query = Q()
                    for token in tokens:
                        token_query |= (
                            Q(name__icontains=token) |
                            Q(sku__icontains=token) |
                            Q(category__icontains=token)
                        )

                    products = Product.objects.filter(filters).filter(
                        token_query
                    ).select_related('parent').distinct()

            # Limit to reasonable number for scoring
            products = products[:limit * 3]

            if not products.exists():
                return {
                    'success': True,
                    'count': 0,
                    'products': [],
                    'message': f'No products found matching "{query}"'
                }

            # Calculate fuzzy match scores and prepare results
            results = []
            query_lower = query.lower()
            query_tokens = set(t.strip().lower() for t in query.split() if len(t.strip()) > 2)

            for product in products:
                # Calculate similarity score (sequence matching)
                name_similarity = SequenceMatcher(
                    None,
                    query_lower,
                    product.name.lower()
                ).ratio()

                # Token-based matching (how many query words appear in product name)
                product_name_lower = product.name.lower()
                token_matches = sum(1 for token in query_tokens if token in product_name_lower)
                token_score = token_matches / max(len(query_tokens), 1) if query_tokens else 0

                # Combine scores (prioritize token matching for better word-level matching)
                similarity = max(name_similarity, token_score)

                # Also check parent name if this is a variant
                if product.parent:
                    parent_similarity = SequenceMatcher(
                        None,
                        query_lower,
                        product.parent.name.lower()
                    ).ratio()

                    parent_name_lower = product.parent.name.lower()
                    parent_token_matches = sum(1 for token in query_tokens if token in parent_name_lower)
                    parent_token_score = parent_token_matches / max(len(query_tokens), 1) if query_tokens else 0

                    similarity = max(similarity, parent_similarity, parent_token_score)
                else:
                    pass  # similarity already set

                product_info = {
                    'id': product.id,
                    'name': product.name,
                    'sku': product.sku,
                    'category': product.category,
                    'quantity_in_stock': product.quantity,
                    'unit_price': str(product.unit_price) if product.unit_price else None,
                    'match_score': round(similarity, 2),
                    'is_variant': product.parent is not None,
                    'parent_product': None,
                }

                if product.parent:
                    product_info['parent_product'] = {
                        'id': product.parent.id,
                        'name': product.parent.name,
                        'sku': product.parent.sku,
                    }

                results.append(product_info)

            # Sort by match score and limit results
            results.sort(key=lambda x: x['match_score'], reverse=True)
            results = results[:limit]

            return {
                'success': True,
                'count': len(results),
                'products': results,
                'query': query,
                'message': f'Found {len(results)} product(s) matching "{query}"'
            }

        except ClientUser.DoesNotExist:
            return {'error': f'Client with ID {client_id} not found'}
        except Exception as e:
            return {'error': f'Search failed: {str(e)}'}


# =============================================================================
# SEARCH INVENTORY PRODUCTS (broader, for inventory agent)
# =============================================================================


class SearchInventoryProductsInput(BaseModel):
    query: str = Field(default="", description="Search by product name, SKU, brand, or category")
    client_id: Optional[int] = Field(default=None, description="Filter by client ID")
    supplier_id: Optional[int] = Field(default=None, description="Filter by supplier (vendor) ID")
    brand: Optional[str] = Field(default=None, description="Filter by brand name")
    category: Optional[str] = Field(default=None, description="Filter by category")
    limit: int = Field(default=10, description="Max results")


class SearchInventoryProductsTool(BaseTool):
    """Search parent products by name, SKU, brand, category, or client. Read-only."""

    name: str = "search_inventory_products"
    description: str = """
    Search products (parent products only) by name, SKU, brand, category, supplier, or client.
    Returns product list with total quantity and variant count.
    Read-only.
    """
    args_schema: Type[BaseModel] = SearchInventoryProductsInput

    def _run(self, query: str = "", client_id: Optional[int] = None, supplier_id: Optional[int] = None, brand: Optional[str] = None, category: Optional[str] = None, limit: int = 10) -> Dict[str, Any]:
        return self._search_sync(query, client_id, supplier_id, brand, category, min(limit, 30))

    async def _arun(self, query: str = "", client_id: Optional[int] = None, supplier_id: Optional[int] = None, brand: Optional[str] = None, category: Optional[str] = None, limit: int = 10) -> Dict[str, Any]:
        return await sync_to_async(self._search_sync)(query, client_id, supplier_id, brand, category, min(limit, 30))

    def _search_sync(self, query: str, client_id: Optional[int], supplier_id: Optional[int], brand: Optional[str], category: Optional[str], limit: int) -> Dict[str, Any]:
        qs = Product.objects.filter(parent__isnull=True)

        if query:
            qs = qs.filter(
                Q(name__icontains=query)
                | Q(sku__icontains=query)
                | Q(brand__icontains=query)
                | Q(category__icontains=query)
            )
        if client_id:
            qs = qs.filter(client_id=client_id)
        if supplier_id:
            qs = qs.filter(supplier_id=supplier_id)
        if brand:
            qs = qs.filter(brand__icontains=brand)
        if category:
            qs = qs.filter(category__icontains=category)

        total = qs.count()
        results = []
        for p in qs.order_by("name")[:limit]:
            variant_count = p.variants.count()
            total_qty = p.inventory_locations.aggregate(t=Sum("quantity"))["t"] or 0
            results.append({
                "id": p.id,
                "name": p.name,
                "sku": p.sku or None,
                "brand": p.brand or None,
                "category": p.category or None,
                "supplier": p.supplier.name if p.supplier else None,
                "supplier_id": p.supplier_id,
                "variant_count": variant_count,
                "total_quantity": total_qty,
                "alert_on_quantity": p.alert_on_quantity,
                "unit_cost": float(p.unit_cost) if p.unit_cost is not None else None,
                "unit_price": float(p.unit_price) if p.unit_price is not None else None,
                "is_active": p.is_active,
            })

        if not results:
            return {"message": "No products found.", "count": 0}

        return {"total_matches": total, "showing": len(results), "products": results}


# =============================================================================
# GET PRODUCT DETAILS
# =============================================================================


class GetInventoryProductDetailsInput(BaseModel):
    product_id: int = Field(description="ID of the product")


class GetInventoryProductDetailsTool(BaseTool):
    """Get full product details with variants, stock levels, and locations. Read-only."""

    name: str = "get_inventory_product_details"
    description: str = """
    Get full product details with variants, inventory locations, stock levels, and low-stock status.
    Read-only.
    """
    args_schema: Type[BaseModel] = GetInventoryProductDetailsInput

    def _run(self, product_id: int) -> Dict[str, Any]:
        return self._get_sync(product_id)

    async def _arun(self, product_id: int) -> Dict[str, Any]:
        return await sync_to_async(self._get_sync)(product_id)

    def _get_sync(self, product_id: int) -> Dict[str, Any]:
        try:
            product = Product.objects.select_related("supplier", "client").get(id=product_id)
        except Product.DoesNotExist:
            return {"error": f"Product {product_id} not found"}

        locations = []
        for loc in product.inventory_locations.select_related("location").all():
            locations.append({
                "location_id": loc.location_id,
                "location": loc.location.name,
                "quantity": loc.quantity,
                "client": loc.client.name if loc.client else None,
                "shopify_integration": loc.shopify_integration or None,
            })

        # Parent products may hold stock on variants, not direct locations.
        total_qty = product.quantity
        is_low_stock = (
            product.alert_on_quantity is not None
            and total_qty <= product.alert_on_quantity
        )

        variants = []
        for v in product.variants.all()[:50]:
            v_qty = v.inventory_locations.aggregate(t=Sum("quantity"))["t"] or 0
            variants.append({
                "id": v.id,
                "name": v.name,
                "sku": v.sku or None,
                "colors": v.colors or [],
                "quantity": v_qty,
                "unit_cost": float(v.unit_cost) if v.unit_cost else None,
                "unit_price": float(v.unit_price) if v.unit_price else None,
            })

        return {
            "id": product.id,
            "name": product.name,
            "sku": product.sku or None,
            "brand": product.brand or None,
            "category": product.category or None,
            "supplier": product.supplier.name if product.supplier else None,
            "client": product.client.name if product.client else None,
            "total_quantity": total_qty,
            "alert_on_quantity": product.alert_on_quantity,
            "is_low_stock": is_low_stock,
            "unit_cost": float(product.unit_cost) if product.unit_cost else None,
            "unit_price": float(product.unit_price) if product.unit_price else None,
            "supplier_id": product.supplier_id,
            "is_active": product.is_active,
            "shopify_integration": product.shopify_integration or None,
            "storefront_url": product.storefront_url or None,
            "colors": list(product.colors or []),
            "locations": locations,
            "variant_count": len(variants),
            "variants": variants,
        }


# =============================================================================
# GET INVENTORY SUMMARY
# =============================================================================


class GetInventorySummaryInput(BaseModel):
    client_id: Optional[int] = Field(default=None, description="Filter by client ID (optional)")


class GetInventorySummaryTool(BaseTool):
    """Get inventory summary stats. Read-only."""

    name: str = "get_inventory_summary"
    description: str = """
    Get inventory summary: total products, total SKUs, total quantity, low-stock count.
    Optionally filter by client. Read-only.
    """
    args_schema: Type[BaseModel] = GetInventorySummaryInput

    def _run(self, client_id: Optional[int] = None) -> Dict[str, Any]:
        return self._get_sync(client_id)

    async def _arun(self, client_id: Optional[int] = None) -> Dict[str, Any]:
        return await sync_to_async(self._get_sync)(client_id)

    def _get_sync(self, client_id: Optional[int]) -> Dict[str, Any]:
        qs = Product.objects.filter(parent__isnull=True)
        if client_id:
            qs = qs.filter(client_id=client_id)

        total_products = qs.count()
        total_skus = Product.objects.filter(
            Q(parent__in=qs) | Q(id__in=qs, parent__isnull=True)
        ).exclude(sku__isnull=True).exclude(sku="").count()

        total_qty = qs.aggregate(t=Sum("inventory_locations__quantity"))["t"] or 0

        low_stock_count = 0
        for p in qs.filter(alert_on_quantity__isnull=False):
            p_qty = p.inventory_locations.aggregate(t=Sum("quantity"))["t"] or 0
            if p_qty <= p.alert_on_quantity:
                low_stock_count += 1

        return {
            "total_products": total_products,
            "total_skus": total_skus,
            "total_quantity": total_qty,
            "low_stock_count": low_stock_count,
        }


# =============================================================================
# GET LOW STOCK PRODUCTS
# =============================================================================


class GetLowStockProductsInput(BaseModel):
    client_id: Optional[int] = Field(default=None, description="Filter by client ID")
    limit: int = Field(default=20, description="Max results")


class GetLowStockProductsTool(BaseTool):
    """List products at or below their alert quantity threshold. Read-only."""

    name: str = "get_low_stock_products"
    description: str = """
    List products at or below their low-stock alert threshold.
    Returns product name, current quantity, and alert threshold. Read-only.
    """
    args_schema: Type[BaseModel] = GetLowStockProductsInput

    def _run(self, client_id: Optional[int] = None, limit: int = 20) -> Dict[str, Any]:
        return self._get_sync(client_id, min(limit, 50))

    async def _arun(self, client_id: Optional[int] = None, limit: int = 20) -> Dict[str, Any]:
        return await sync_to_async(self._get_sync)(client_id, min(limit, 50))

    def _get_sync(self, client_id: Optional[int], limit: int) -> Dict[str, Any]:
        qs = Product.objects.filter(parent__isnull=True, alert_on_quantity__isnull=False)
        if client_id:
            qs = qs.filter(client_id=client_id)

        low_stock = []
        for p in qs.select_related("supplier", "client"):
            p_qty = p.inventory_locations.aggregate(t=Sum("quantity"))["t"] or 0
            if p_qty <= p.alert_on_quantity:
                low_stock.append({
                    "id": p.id, "name": p.name, "sku": p.sku or None,
                    "current_quantity": p_qty, "alert_threshold": p.alert_on_quantity,
                    "client": p.client.name if p.client else None,
                    "supplier": p.supplier.name if p.supplier else None,
                })
            if len(low_stock) >= limit:
                break

        if not low_stock:
            return {"message": "No products are below their low-stock threshold.", "count": 0}

        return {"count": len(low_stock), "low_stock_products": low_stock}


# =============================================================================
# CREATE STOCK MOVEMENT
# =============================================================================


class CreateStockMovementInput(BaseModel):
    product_id: int = Field(description="ID of the product (variant or parent)")
    quantity_delta: int = Field(description="Quantity change: positive to add, negative to remove")
    movement_type: str = Field(default="adjustment", description="Type: adjustment, shipment_in, shipment_out")
    note: str = Field(default="", description="Reason for the adjustment")
    location_id: Optional[int] = Field(default=None, description="Location ID (uses default if not specified)")


class CreateStockMovementTool(BaseTool):
    """Adjust inventory by creating a stock movement. Requires HITL approval."""

    name: str = "create_stock_movement"
    description: str = """
    Create a stock movement to adjust inventory.
    Positive quantity_delta adds stock, negative removes.
    """
    args_schema: Type[BaseModel] = CreateStockMovementInput

    def _run(self, product_id: int, quantity_delta: int, movement_type: str = "adjustment", note: str = "", location_id: Optional[int] = None) -> Dict[str, Any]:
        return self._create_sync(product_id, quantity_delta, movement_type, note, location_id)

    async def _arun(self, product_id: int, quantity_delta: int, movement_type: str = "adjustment", note: str = "", location_id: Optional[int] = None) -> Dict[str, Any]:
        return await sync_to_async(self._create_sync)(product_id, quantity_delta, movement_type, note, location_id)

    def _create_sync(self, product_id: int, quantity_delta: int, movement_type: str, note: str, location_id: Optional[int]) -> Dict[str, Any]:
        from inventory.models import StockMovement, Location, InventoryLocation

        try:
            product = Product.objects.get(id=product_id)
        except Product.DoesNotExist:
            return {"error": f"Product {product_id} not found"}

        if location_id:
            try:
                location = Location.objects.get(id=location_id)
            except Location.DoesNotExist:
                return {"error": f"Location {location_id} not found"}
        else:
            location = Location.get_default_location()

        current_qty = product.inventory_locations.aggregate(t=Sum("quantity"))["t"] or 0

        movement = StockMovement(
            product=product, movement_type=movement_type,
            quantity_delta=quantity_delta, quantity_before=current_qty,
            note=note, source="manual",
        )

        # IMPORTANT: Pass quantity_delta (not quantity) to InventoryLocation here.
        # StockMovement.get_location_adjustment_entities() reads the `quantity_delta`
        # attribute from each location_changes entry; without it, stock silently no-ops.
        movement.location_changes = [
            InventoryLocation(
                product=product,
                location=location,
                quantity_delta=quantity_delta,
            )
        ]
        movement.save()

        return {
            "success": True, "product": product.name,
            "movement_type": movement_type, "quantity_delta": quantity_delta,
            "quantity_before": current_qty, "quantity_after": movement.quantity_after,
            "location": location.name, "note": note,
            "message": f"Stock adjusted: {product.name} {'+' if quantity_delta > 0 else ''}{quantity_delta} at {location.name}.",
        }


# =============================================================================
# GET STOCK MOVEMENTS
# =============================================================================


class GetStockMovementsInput(BaseModel):
    product_id: int = Field(description="Product ID to get movement history for")
    limit: int = Field(default=10, description="Max results")
    source: Optional[str] = Field(
        default=None,
        description="Filter by source: shopify, email, form, system, other, manual",
    )
    movement_type: Optional[str] = Field(
        default=None,
        description="Filter by type: adjustment, shipment_in, shipment_out",
    )
    staff_id: Optional[int] = Field(
        default=None, description="Filter by staff user id who performed the movement"
    )


class GetStockMovementsTool(BaseTool):
    """Get stock movement history for a product. Read-only."""

    name: str = "get_stock_movements"
    description: str = (
        "Get stock movement history for a product, optionally filtered by source, "
        "movement_type, or staff. Read-only."
    )
    args_schema: Type[BaseModel] = GetStockMovementsInput

    def _run(
        self,
        product_id: int,
        limit: int = 10,
        source: Optional[str] = None,
        movement_type: Optional[str] = None,
        staff_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        return self._get_sync(product_id, min(limit, 30), source, movement_type, staff_id)

    async def _arun(
        self,
        product_id: int,
        limit: int = 10,
        source: Optional[str] = None,
        movement_type: Optional[str] = None,
        staff_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        return await sync_to_async(self._get_sync)(
            product_id, min(limit, 30), source, movement_type, staff_id
        )

    def _get_sync(
        self,
        product_id: int,
        limit: int,
        source: Optional[str],
        movement_type: Optional[str],
        staff_id: Optional[int],
    ) -> Dict[str, Any]:
        from inventory.models import StockMovement

        try:
            product = Product.objects.get(id=product_id)
        except Product.DoesNotExist:
            return {"error": f"Product {product_id} not found"}

        qs = StockMovement.objects.filter(product=product).select_related("staff")
        if source:
            qs = qs.filter(source=source)
        if movement_type:
            qs = qs.filter(movement_type=movement_type)
        if staff_id is not None:
            qs = qs.filter(staff_id=staff_id)

        movements = []
        for m in qs.order_by("-performed_at")[:limit]:
            movements.append({
                "id": m.id, "movement_type": m.movement_type,
                "quantity_delta": m.quantity_delta, "quantity_before": m.quantity_before,
                "quantity_after": m.quantity_after, "source": m.source,
                "note": m.note or None,
                "staff": m.staff.name if m.staff else None,
                "staff_id": m.staff_id,
                "performed_at": str(m.performed_at),
            })

        if not movements:
            return {"message": f"No stock movements found for '{product.name}'.", "count": 0}

        return {"product": product.name, "count": len(movements), "movements": movements}


# =============================================================================
# SEARCH LOCATIONS
# =============================================================================


class SearchLocationsInput(BaseModel):
    query: str = Field(default="", description="Search by location name")


class SearchLocationsTool(BaseTool):
    """List warehouse/storage locations. Read-only."""

    name: str = "search_inventory_locations"
    description: str = "List warehouse and storage locations. Read-only."
    args_schema: Type[BaseModel] = SearchLocationsInput

    def _run(self, query: str = "") -> Dict[str, Any]:
        return self._search_sync(query)

    async def _arun(self, query: str = "") -> Dict[str, Any]:
        return await sync_to_async(self._search_sync)(query)

    def _search_sync(self, query: str) -> Dict[str, Any]:
        from inventory.models import Location

        qs = Location.objects.all()
        if query:
            qs = qs.filter(name__icontains=query)

        locations = [
            {
                "id": loc.id,
                "name": loc.name,
                "ordering": loc.ordering,
                "is_active": loc.is_active,
            }
            for loc in qs.order_by("ordering", "name")
        ]

        if not locations:
            return {"message": "No locations found.", "count": 0}

        return {"count": len(locations), "locations": locations}
