"""
LangChain tools for inventory and product management.
"""
from typing import Any, Dict, List, Optional, Type
from pydantic import BaseModel, Field
from langchain_core.tools import BaseTool
from asgiref.sync import sync_to_async
from inventory.models import Product
from user.models import ClientUser
from django.db.models import Q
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
