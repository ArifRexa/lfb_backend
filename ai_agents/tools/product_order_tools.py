"""
Tools for product and order management.

These tools allow AI agents to:
- Search for existing products
- Create new products with variants
- Create sales orders
- Add order items
"""

import logging
from typing import Optional
from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)


# ============================================================================
# SEARCH PRODUCT TOOL
# ============================================================================


class SearchProductInput(BaseModel):
    """Input for SearchProductTool."""

    client_id: int = Field(description="Client ID to search products for (also searches global products)")
    query: str = Field(description="Product name or keyword to search (e.g., 'T-shirt', 'Chef Coat', 'Cap')")
    color: Optional[str] = Field(
        default=None,
        description="Optional color to filter by (e.g., 'White', 'Black', 'Navy')"
    )
    size: Optional[str] = Field(
        default=None,
        description="Optional size to filter by (e.g., 'S', 'M', 'L', 'XL', '2XL')"
    )


class SearchProductTool(BaseTool):
    """
    Search for products in inventory.

    Searches BOTH client-specific products AND global products (client=null).
    Returns parent products with their matching variants.
    """

    name: str = "search_product"
    description: str = """Search for products in the inventory database.

    Use this to find existing products before creating new ones.
    Searches by product name, and optionally filters by color and size.

    IMPORTANT: Most products are global (not client-specific).
    The search includes both client products AND global products.

    Returns list of parent products with:
    - id, name, sku, category
    - quantity, unit_price, unit_cost
    - variants: list of variants matching color/size filter
      - Each variant has: id, parent_id, name (size), sku, colors[], quantity, unit_price
      - parent_id is CRITICAL: use this to verify all variants come from the SAME parent!
    - available_sizes: all sizes available for this product
    - available_colors: all colors available for this product

    COLOR FILTERING: When you specify color="White", only variants containing "White" in their colors array are returned.
    """
    args_schema: type[BaseModel] = SearchProductInput

    def _run(
        self,
        client_id: int,
        query: str,
        color: Optional[str] = None,
        size: Optional[str] = None,
    ) -> dict:
        """Search for products by name, optionally filtering by color/size."""
        from inventory.models import Product
        from django.db.models import Q, Prefetch

        try:
            # Search PARENT products (products without parent)
            # Include both client-specific AND global products
            queryset = Product.objects.filter(
                Q(client_id=client_id) | Q(client__isnull=True),
                parent__isnull=True,  # Only parent products
                is_active=True,
            )

            # Search by name (case-insensitive)
            search_terms = query.lower().split()
            name_q = Q()
            for term in search_terms:
                name_q &= Q(name__icontains=term)
            queryset = queryset.filter(name_q)

            # Build variant filter for prefetch
            variant_filter = Q(is_active=True)
            if color:
                # Colors are stored in an array, search within array elements
                variant_filter &= Q(colors__icontains=color)
            if size:
                # Size is often in the variant name (e.g., "2XL", "L", "Adjustable")
                variant_filter &= Q(name__icontains=size)

            # Prefetch matching variants
            queryset = queryset.prefetch_related(
                Prefetch(
                    'variants',
                    queryset=Product.objects.filter(variant_filter),
                    to_attr='matching_variants'
                )
            )

            # Order by name and limit results
            queryset = queryset.order_by('name')[:15]
            products = list(queryset)

            if not products:
                return {
                    "success": True,
                    "found": False,
                    "count": 0,
                    "products": [],
                    "message": f"No products found matching '{query}'",
                    "search_tip": "Try simpler terms (e.g., 'T-shirt' instead of 'Bella Canvas T-shirt')",
                }

            # Format results
            results = []
            for product in products:
                variants = getattr(product, 'matching_variants', [])

                # If color/size filter applied but no variants match, skip this parent
                if (color or size) and not variants:
                    continue

                product_data = {
                    "id": product.id,
                    "name": product.name,
                    "sku": product.sku or "",
                    "category": product.category or "",
                    "is_global": product.client_id is None,
                    "unit_price": float(product.unit_price) if product.unit_price else None,
                    "unit_cost": float(product.unit_cost) if product.unit_cost else None,
                }

                # Add matching variants with color/size info
                # Include parent_id so AI can verify all variants come from the same parent
                product_data["variants"] = [
                    {
                        "id": v.id,
                        "parent_id": product.id,  # CRITICAL: parent_id for verification
                        "name": v.name,  # Usually size (e.g., "L", "2XL")
                        "sku": v.sku,
                        "colors": v.colors or [],  # Color options
                        "quantity": v.quantity,
                        "unit_price": float(v.unit_price) if v.unit_price else None,
                    }
                    for v in variants[:20]  # Limit variants to 20
                ]
                product_data["variant_count"] = len(variants)
                product_data["available_sizes"] = list(set(v.name for v in variants if v.name))
                product_data["available_colors"] = list(set(
                    c for v in variants for c in (v.colors or [])
                ))[:10]

                results.append(product_data)

            # If no results after filtering
            if not results:
                return {
                    "success": True,
                    "found": False,
                    "count": 0,
                    "products": [],
                    "message": f"No products found matching '{query}'" +
                              (f" with color '{color}'" if color else "") +
                              (f" with size '{size}'" if size else ""),
                }

            return {
                "success": True,
                "found": True,
                "count": len(results),
                "products": results,
                "message": f"Found {len(results)} product(s) matching '{query}'",
            }

        except Exception as e:
            logger.error(f"Error searching products: {e}", exc_info=True)
            return {
                "success": False,
                "error": str(e),
                "products": [],
            }


# ============================================================================
# CREATE PRODUCT TOOL
# ============================================================================


class CreateProductInput(BaseModel):
    """Input for CreateProductTool."""

    client_id: int = Field(description="Client ID who owns this product")
    name: str = Field(description="Product name")
    parent_id: Optional[int] = Field(
        default=None,
        description="Parent product ID if this is a variant"
    )
    category: Optional[str] = Field(default=None, description="Product category")
    sku: Optional[str] = Field(default=None, description="SKU code")
    quantity: int = Field(default=0, description="Initial stock quantity")
    unit_price: Optional[float] = Field(default=None, description="Selling price per unit")
    unit_cost: Optional[float] = Field(default=None, description="Cost per unit")


class CreateProductTool(BaseTool):
    """
    Create a new product in inventory.

    Use this after searching and confirming the product doesn't exist.
    Can create parent products or variants (by specifying parent_id).
    """

    name: str = "create_product"
    description: str = """Create a new product in the inventory database.

    IMPORTANT: Always search first using search_product to avoid duplicates!

    For variants (sizes, colors):
    - First create parent product (e.g., "T-shirt")
    - Then create variants with parent_id (e.g., "T-shirt Small" with parent_id of T-shirt)

    Returns the created product's ID and details.
    """
    args_schema: type[BaseModel] = CreateProductInput

    def _run(
        self,
        client_id: int,
        name: str,
        parent_id: Optional[int] = None,
        category: Optional[str] = None,
        sku: Optional[str] = None,
        quantity: int = 0,
        unit_price: Optional[float] = None,
        unit_cost: Optional[float] = None,
    ) -> dict:
        """Create a new product."""
        from inventory.models import Product

        try:
            # Validate parent if provided
            parent_product = None
            if parent_id:
                try:
                    parent_product = Product.objects.get(
                        id=parent_id,
                        client_id=client_id,
                        is_active=True,
                        parent__isnull=True,  # Parent must not itself be a variant
                    )
                except Product.DoesNotExist:
                    return {
                        "success": False,
                        "error": f"Parent product {parent_id} not found or is itself a variant",
                    }

            # Create product
            product = Product.objects.create(
                client_id=client_id,
                name=name,
                parent=parent_product,
                category=category or "",
                sku=sku or "",
                quantity=quantity,
                unit_price=unit_price,
                unit_cost=unit_cost,
            )

            logger.info(
                f"✅ Created product: {product.name} (ID: {product.id}) "
                f"for client {client_id}"
                + (f" as variant of {parent_product.name}" if parent_product else "")
            )

            return {
                "success": True,
                "product_id": product.id,
                "name": product.name,
                "sku": product.sku,
                "category": product.category,
                "quantity": product.quantity,
                "is_variant": parent_id is not None,
                "parent_id": parent_id,
                "message": f"Created product: {product.name}",
            }

        except Exception as e:
            logger.error(f"Error creating product: {e}", exc_info=True)
            return {
                "success": False,
                "error": str(e),
            }


# ============================================================================
# CREATE SALES ORDER TOOL
# ============================================================================


class CreateSalesOrderInput(BaseModel):
    """Input for CreateSalesOrderTool."""

    client_id: int = Field(description="Client ID")
    project_id: int = Field(description="Project ID this order is for")
    status: str = Field(
        default="pending",
        description="Order status (pending, confirmed, in_progress, delivered)"
    )
    is_ai_generated: bool = Field(
        default=True,
        description="Mark as AI generated"
    )
    extraction_summary: str = Field(
        default="",
        description="Summary of what was extracted"
    )
    confidence: str = Field(
        default="high",
        description="Extraction confidence: high, medium, low"
    )
    ambiguities: list[str] = Field(
        default_factory=list,
        description="List of uncertainties or issues"
    )


class CreateSalesOrderTool(BaseTool):
    """
    Create a sales order linked to a project.

    Creates an Order record with PENDING status for PM approval.
    Returns order_id which you'll need for adding order items.
    """

    name: str = "create_sales_order"
    description: str = """Create a new sales order in the system.

    This creates an Order record linked to the project and client.
    Order is created in 'pending' status and requires PM approval.

    Valid status values: pending, confirmed, in_progress, delivered

    IMPORTANT: Save the order_id from the response - you'll need it to add order items!

    Returns:
    - order_id: The created order's ID (USE THIS for add_order_item!)
    - status, timestamps
    """
    args_schema: type[BaseModel] = CreateSalesOrderInput

    def _run(
        self,
        client_id: int,
        project_id: int,
        status: str = "pending",
        is_ai_generated: bool = True,
        extraction_summary: str = "",
        confidence: str = "high",
        ambiguities: list[str] = None,
    ) -> dict:
        """Create a sales order."""
        from client.models import Order
        from project.models import Project
        from user.models import ClientUser

        try:
            # Validate client
            try:
                client = ClientUser.objects.get(id=client_id, is_active=True)
            except ClientUser.DoesNotExist:
                return {
                    "success": False,
                    "error": f"Client {client_id} not found",
                }

            # Validate project
            try:
                project = Project.objects.get(id=project_id, is_active=True)
            except Project.DoesNotExist:
                return {
                    "success": False,
                    "error": f"Project {project_id} not found",
                }

            # Build AI metadata
            ai_processing_notes = {
                "confidence": confidence,
                "extraction_summary": extraction_summary,
                "ambiguities": ambiguities or [],
            }

            # Create order
            order = Order.objects.create(
                client=client,
                project=project,
                status=status,
                is_ai_generated=is_ai_generated,
                ai_processing_notes=ai_processing_notes,
            )

            logger.info(
                f"✅ Created sales order: Order #{order.id} for Project {project.code} "
                f"(Client: {client.name})"
            )

            return {
                "success": True,
                "order_id": order.id,
                "status": order.status,
                "client_id": client_id,
                "project_id": project_id,
                "project_code": project.code,
                "confidence": confidence,
                "message": f"Created sales order #{order.id} for project {project.code}",
            }

        except Exception as e:
            logger.error(f"Error creating sales order: {e}", exc_info=True)
            return {
                "success": False,
                "error": str(e),
            }


# ============================================================================
# ADD ORDER ITEM TOOL
# ============================================================================


class AddOrderItemInput(BaseModel):
    """Input for AddOrderItemTool."""

    order_id: int = Field(description="Order ID returned from create_sales_order")
    product_id: int = Field(description="Product ID to add")
    quantity: int = Field(description="Quantity to order")
    color: Optional[str] = Field(
        default=None,
        description="Color requested by customer (e.g., 'White', 'Black', 'Navy'). Get this from the customer's request in chat."
    )
    rate: Optional[float] = Field(
        default=None,
        description="Price per unit (uses product.unit_price if not provided)"
    )


class AddOrderItemTool(BaseTool):
    """
    Add an item to a sales order.

    Creates an OrderItem record linking a product to an order with quantity.
    """

    name: str = "add_order_item"
    description: str = """Add a product item to a sales order.

    IMPORTANT: You must have the order_id from create_sales_order first!

    This creates an OrderItem record with:
    - order_id (from create_sales_order)
    - product_id (from search_product or create_product)
    - quantity
    - color (IMPORTANT: pass the color requested by customer, e.g., "White", "Black")
    - rate (optional, defaults to product.unit_price)

    ALWAYS include the color from the customer's request!
    - If customer said "White T-shirts", pass color="White"
    - If customer said "Navy Blue Hoodies", pass color="Navy Blue"

    Returns success status and item details.
    """
    args_schema: type[BaseModel] = AddOrderItemInput

    def _run(
        self,
        order_id: int,
        product_id: int,
        quantity: int,
        color: Optional[str] = None,
        rate: Optional[float] = None,
    ) -> dict:
        """Add an order item."""
        from client.models import Order, OrderItem
        from inventory.models import Product

        try:
            # Validate order
            try:
                order = Order.objects.get(id=order_id, is_active=True)
            except Order.DoesNotExist:
                return {
                    "success": False,
                    "error": f"Order {order_id} not found",
                }

            # Validate product
            try:
                product = Product.objects.get(id=product_id, is_active=True)
            except Product.DoesNotExist:
                return {
                    "success": False,
                    "error": f"Product {product_id} not found",
                }

            # Use product price if rate not provided
            if rate is None and product.unit_price:
                rate = product.unit_price

            # Check stock availability (warning only, don't block)
            stock_warning = None
            if product.quantity < quantity:
                stock_warning = (
                    f"⚠️ Low stock: Product '{product.name}' has {product.quantity} units, "
                    f"but order requires {quantity} units"
                )
                logger.warning(stock_warning)

            # Create order item with color (OrderItem uses unit_price, not rate)
            order_item = OrderItem.objects.create(
                order=order,
                product=product,
                quantity=quantity,
                color=color or "",  # Save the customer's requested color
                unit_price=rate if rate else 0,
            )

            logger.info(
                f"✅ Added order item: {product.name} (x{quantity}) "
                f"color={color or 'N/A'} to Order #{order.id}"
            )

            return {
                "success": True,
                "order_item_id": order_item.id,
                "order_id": order_id,
                "product_id": product_id,
                "product_name": product.name,
                "quantity": quantity,
                "color": color,
                "rate": float(rate) if rate else None,
                "stock_available": product.quantity,
                "stock_warning": stock_warning,
                "message": f"Added {quantity}x {product.name} ({color or 'no color'}) to order #{order_id}",
            }

        except Exception as e:
            logger.error(f"Error adding order item: {e}", exc_info=True)
            return {
                "success": False,
                "error": str(e),
            }
