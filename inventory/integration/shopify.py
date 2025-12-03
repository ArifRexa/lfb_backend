import os
from typing import Dict, Iterable, List, Optional, Tuple

import httpx
from pydantic import BaseModel, Field, field_validator


APP_SECRET_KEY = os.getenv("SHOPIFY_APP_SECRET_KEY")
APP_CLIENT_ID = os.getenv("SHOPIFY_APP_CLIENT_ID")


def get_access_token(
    store_code: str,
    code: str,
    *,
    client_id: Optional[str] = None,
    client_secret: Optional[str] = None,
    redirect_uri: Optional[str] = None,
    timeout: float = 15.0,
) -> str:
    """
    Exchange a Shopify OAuth code for an access token.

    Args:
        store_code: Shopify store subdomain (e.g., "mystore").
        code: Authorization code returned from Shopify OAuth.
        client_id: Override app client id; defaults to env `SHOPIFY_APP_CLIENT_ID`.
        client_secret: Override app client secret; defaults to env `SHOPIFY_APP_SECRET_KEY`.
        redirect_uri: Optional redirect URI used during OAuth (if required by setup).
        timeout: Request timeout in seconds.

    Returns:
        Access token string.

    Raises:
        httpx.HTTPStatusError: If Shopify responds with a non-2xx status.
        KeyError: If token is missing in response.
        ValueError: If required credentials are missing.
    """
    client_id = client_id or APP_CLIENT_ID
    client_secret = client_secret or APP_SECRET_KEY

    if not client_id or not client_secret:
        raise ValueError("Shopify app credentials are required to fetch access token.")

    payload = {
        "client_id": client_id,
        "client_secret": client_secret,
        "code": code,
    }
    if redirect_uri:
        payload["redirect_uri"] = redirect_uri

    with httpx.Client(timeout=timeout) as client:
        response = client.post(
            f"https://{store_code}.myshopify.com/admin/oauth/access_token",
            json=payload,
        )
        response.raise_for_status()
        data = response.json()
        return data["access_token"]


def get_admin_graphql_url(store_code, api_version="2025-10"):
    """
    Build the admin GraphQL endpoint URL for a given Shopify store.

    Args:
        store_code: Shopify store subdomain (e.g., "mystore").
        api_version: Shopify Admin API version to target.

    Returns:
        Fully qualified HTTPS URL for the store's admin GraphQL endpoint.
    """
    return f"https://{store_code}.myshopify.com/admin/api/{api_version}/graphql.json"


class ShopifyProduct(BaseModel):
    shopify_object_id: str = Field(alias="id")
    name: str = Field(alias="title")
    quantity: int = Field(alias="totalInventory")
    category: str = Field(alias="category")

    @field_validator("category", mode="before")
    def extract_category(cls, v):
        if isinstance(v, dict):
            return v.get("name")
        return v


def _execute_graphql(
    client: httpx.Client,
    store_code: str,
    access_token: str,
    query: str,
    variables: Optional[Dict] = None,
    api_version: str = "2025-10",
) -> Dict:
    """Execute a Shopify GraphQL request and return the JSON payload."""
    response = client.post(
        get_admin_graphql_url(store_code, api_version),
        headers={"X-Shopify-Access-Token": access_token},
        json={"query": query, "variables": variables or {}},
    )
    response.raise_for_status()
    payload = response.json()

    if payload.get("errors"):
        raise httpx.HTTPStatusError(
            message=str(payload["errors"]),
            request=response.request,
            response=response,
        )
    return payload["data"]


def fetch_products_page(
    store_code: str,
    access_token: str,
    *,
    cursor: Optional[str] = None,
    limit: int = 100,
    api_version: str = "2025-10",
    timeout: float = 20.0,
) -> Tuple[List[ShopifyProduct], Optional[str]]:
    """
    Fetch a single page of products from Shopify.

    Returns:
        Tuple of parsed products and the next page cursor (None if no more pages).
    """
    query = """
        query GetProducts($first: Int!, $after: String) {
            products(first: $first, after: $after) {
                edges {
                    cursor
                    node {
                        id
                        title
                        totalInventory
                        category { name }
                    }
                }
                pageInfo {
                    hasNextPage
                    endCursor
                }
            }
        }
    """
    variables = {"first": limit, "after": cursor}

    with httpx.Client(timeout=timeout) as client:
        data = _execute_graphql(
            client,
            store_code,
            access_token,
            query,
            variables,
            api_version=api_version,
        )

    products_data = data["products"]["edges"]
    products = [
        ShopifyProduct.model_validate(edge["node"], from_attributes=True)
        for edge in products_data
    ]

    page_info = data["products"]["pageInfo"]
    next_cursor = page_info["endCursor"] if page_info["hasNextPage"] else None
    return products, next_cursor


def iter_products(
    store_code: str,
    access_token: str,
    *,
    limit: int = 100,
    api_version: str = "2025-10",
) -> Iterable[ShopifyProduct]:
    """
    Iterate through all products available to the Shopify app using efficient paging.
    """
    cursor: Optional[str] = None
    while True:
        products, cursor = fetch_products_page(
            store_code,
            access_token,
            cursor=cursor,
            limit=limit,
            api_version=api_version,
        )
        for product in products:
            yield product
        if not cursor:
            break


def sync_product_to_inventory(shopify_product: ShopifyProduct, store_code: str):
    """
    Create or update an inventory.Product record from a Shopify product payload.
    """
    from django.utils import timezone
    from inventory.models import Product

    now_iso = timezone.now().isoformat()
    integration_key = {
        store_code: {
            "id": shopify_product.shopify_object_id,
            "last_sync_at": now_iso,
        }
    }

    product = Product.objects.filter(
        shopify_integration__contains={
            store_code: {"id": shopify_product.shopify_object_id}
        }
    ).first()

    if product:
        shopify_integration = product.shopify_integration or {}
        shopify_integration.update(integration_key)

        product.name = shopify_product.name
        product.quantity = shopify_product.quantity
        product.category = shopify_product.category or ""
        product.shopify_integration = shopify_integration
        product.save(
            update_fields=["name", "quantity", "category", "shopify_integration", "updated_at"]
            if hasattr(product, "updated_at")
            else ["name", "quantity", "category", "shopify_integration"]
        )
    else:
        product = Product.objects.create(
            name=shopify_product.name,
            quantity=shopify_product.quantity,
            category=shopify_product.category or "",
            shopify_integration=integration_key,
        )

    return product
