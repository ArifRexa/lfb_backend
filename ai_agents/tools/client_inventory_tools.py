"""
Client-facing inventory tools.

GetClientInventoryTool — read own + global LFB products, auto-scoped to the
acting user. Sensitive fields (unit_cost, supplier, shopify_integration, etc.)
are never returned.
"""

from typing import Any, Dict, List, Optional, Type

from django.db.models import Q, Sum
from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field

from ai_agents.tools._scope import get_acting_user, is_client
from ai_agents.services.client_permissions import tenant_owner_for
from inventory.models import Product


class GetClientInventoryInput(BaseModel):
    search: Optional[str] = Field(
        default=None,
        description="Filter by product name, SKU, brand, or category (case-insensitive)",
    )
    category: Optional[str] = Field(
        default=None,
        description="Filter by exact product category string",
    )
    include_global: bool = Field(
        default=True,
        description="If True, also return global LFB products (not tied to any client)",
    )
    limit: int = Field(default=20, description="Max number of parent products to return")


def _safe_product_dict(product: Product, *, is_own: bool) -> Dict[str, Any]:
    quantity = product.quantity
    variants = []
    for v in getattr(product, "_prefetched_variants", []):
        variants.append(
            {
                "id": v.id,
                "name": v.name,
                "sku": v.sku,
                "colors": v.colors or [],
                "quantity": v.quantity,
                "unit_price": str(v.unit_price) if v.unit_price is not None else None,
            }
        )
    return {
        "id": product.id,
        "name": product.name,
        "sku": product.sku,
        "category": product.category,
        "brand": product.brand,
        "colors": product.colors or [],
        "quantity": quantity,
        "unit_price": str(product.unit_price) if product.unit_price is not None else None,
        "image_url": product.image.url if product.image else None,
        "is_own": is_own,
        "variants": variants,
    }


class GetClientInventoryTool(BaseTool):
    name: str = "get_client_inventory"
    description: str = """
    Search or list inventory products for the current client.

    Returns two groups:
    - The client's own products (branded/stored merch tied to their account)
    - Global LFB products available to all clients (pass include_global=True)

    Use this when a client:
    - Asks to search products: "do you have hats?", "find t-shirts", "search inventory for mugs"
    - Asks about their stock: "what products do I have?", "show my inventory"
    - Wants to see available LFB products: "what items can I order?", "show me your products"

    Pass search= to filter by product name, SKU, brand, or category.
    This is the ONLY inventory tool for CLIENT users.
    Does NOT expose cost prices, supplier names, or internal ops data.

    Returns: List of products with id, name, sku, category, brand, colors,
    quantity, unit_price, is_own (True = client's own product), and variants[].
    """
    args_schema: Type[BaseModel] = GetClientInventoryInput

    def _run(
        self,
        search: Optional[str] = None,
        category: Optional[str] = None,
        include_global: bool = True,
        limit: int = 20,
    ) -> List[Dict[str, Any]]:
        user = get_acting_user()
        effective_user = (tenant_owner_for(user) or user) if user else None

        # Build the client-scope filter
        if effective_user and is_client(user):
            scope_q = Q(client=effective_user)
            if include_global:
                scope_q |= Q(client__isnull=True)
        else:
            # staff — return all
            scope_q = Q()

        qs = (
            Product.objects.filter(scope_q, parent__isnull=True, is_active=True)
            .prefetch_related("variants")
            .order_by("name")
        )

        if search:
            qs = qs.filter(
                Q(name__icontains=search)
                | Q(sku__icontains=search)
                | Q(brand__icontains=search)
                | Q(category__icontains=search)
            )
        if category:
            qs = qs.filter(category__iexact=category)

        qs = qs[:limit]

        results = []
        for product in qs:
            product._prefetched_variants = list(product.variants.filter(is_active=True))
            is_own = bool(
                effective_user
                and product.client_id is not None
                and product.client_id == getattr(effective_user, "id", None)
            )
            results.append(_safe_product_dict(product, is_own=is_own))

        return results
