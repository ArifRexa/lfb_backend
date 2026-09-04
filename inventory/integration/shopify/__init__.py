import logging
import os
from decimal import Decimal
from enum import Enum
from typing import TYPE_CHECKING, Dict, Iterable, List, Literal, Optional, Tuple

import httpx
from django.core.cache import cache
from pydantic import BaseModel, Field, field_validator

APP_SECRET_KEY = os.getenv("SHOPIFY_APP_SECRET_KEY")
APP_CLIENT_ID = os.getenv("SHOPIFY_APP_CLIENT_ID")
SHOPIFY_WEBHOOK_BASEURL = os.getenv(
    "SHOPIFY_WEBHOOK_BASEURL", "https://lfb-api.new901.io"
)

SHOPIFY_ORDER_WEBHOOK_URL = (
    SHOPIFY_WEBHOOK_BASEURL + "/api/v1/client/orders/callback/shopify/"
)
SHOPIFY_INVENTORY_WEBHOOK_URL = (
    SHOPIFY_WEBHOOK_BASEURL + "/api/v1/inventory/products/callback/shopify/"
)

GRAPHQL_API_VERSION = "2025-10"
SHOPIFY_DEFAULT_QUANTITY_STATE = "available"
SHOPIFY_INVENTORY_LEVELS_PAGE_SIZE = 50
SHOPIFY_INVENTORY_ITEM_CHUNK_SIZE = 20
SHOPIFY_API_TIMEOUT = 15.0  # seconds


class ShopifyWebhookTopics(Enum):
    INVENTORY_UPDATE = "inventory_levels/update"
    ORDERS_CREATE = "orders/create"


if TYPE_CHECKING:
    from user.models import ClientUser


logger = logging.getLogger(__name__)


PRODUCT_SET_MUTATION = """
mutation createProductAsynchronous(
  $productSet: ProductSetInput!
  $synchronous: Boolean!
) {
  productSet(
    synchronous: $synchronous
    input: $productSet
  ) {
    product {
      id
      lfb_scout: metafield(
        namespace: "LFB_SCOUT"
        key: "product_id"
      ) {
        id
        namespace
        key
        value
      }
      variants(first: 100) {
        edges {
          node {
            id
            lfb_scout: metafield(
              namespace: "LFB_SCOUT"
              key: "variant_id"
            ) {
              id
              namespace
              key
              value
            }
            inventoryItem {
              id
              inventoryLevels(first: 10) {
                edges {
                  node {
                    id
                    location {
                      id
                      name
                    }
                    quantities(names: ["available"]) {
                      name
                      quantity
                    }
                  }
                }
              }
            }
          }
        }
      }
    }

    productSetOperation {
      id
      status
    }

    userErrors {
      code
      field
      message
    }
  }
}
"""


class InventoryLocationData(BaseModel):
    location_id: str
    quantity: int


class ProductVariantsData(BaseModel):
    id: int
    name: str
    unit_price: Decimal | str | int | float = 0
    sku: str = ""
    inventory_quantities: List[InventoryLocationData]


class ProductSetData(BaseModel):
    id: int
    name: str
    variants: List[ProductVariantsData] = Field(default_factory=list)


class ShopifyInventoryLocation(BaseModel):
    shopify_object_id: str | None = Field(alias="shopifyObjectId", default=None)
    location: str = Field(default="Shopify Location")
    quantity: int = Field(default=0, exclude=True)

    @field_validator("location", mode="before")
    def default_location(cls, value):
        return value or "Shopify Location"


class ShopifyVariant(BaseModel):
    shopify_object_id: str = Field(alias="id")
    name: str = Field(alias="title")
    sku: str | None = Field(alias="sku", default="")
    quantity: int = Field(alias="inventoryQuantity", default=0)
    price: Optional[Decimal] = Field(alias="price", default=None)
    inventory_item_id: str | None = Field(alias="inventoryItemId", default=None)
    inventory_locations: List[ShopifyInventoryLocation] = Field(
        default_factory=list, alias="inventoryLocations"
    )

    @field_validator("price", mode="before")
    def convert_price(cls, v):
        if v in (None, ""):
            return None
        try:
            return Decimal(str(v))
        except Exception:
            return None


class ShopifyProduct(BaseModel):
    shopify_object_id: str = Field(alias="id")
    name: str = Field(alias="title")
    quantity: int = Field(alias="totalInventory")
    category: str | None = Field(alias="category")
    variants: List[ShopifyVariant] = Field(default_factory=list, alias="variants")

    @field_validator("category", mode="before")
    def extract_category(cls, v):
        if isinstance(v, dict):
            return v.get("name")
        return v


def get_access_token(
    store_code: str,
    code: Optional[str] = None,
    *,
    client_id: Optional[str] = None,
    client_secret: Optional[str] = None,
    redirect_uri: Optional[str] = None,
    timeout: float = SHOPIFY_API_TIMEOUT,
) -> str:
    """Exchange a Shopify OAuth code for an access token."""
    cache_key = f"shopify_access_token:{store_code}"
    cached_token = cache.get(cache_key)
    if cached_token:
        return cached_token

    client_id = client_id or APP_CLIENT_ID
    client_secret = client_secret or APP_SECRET_KEY

    if not client_id or not client_secret:
        raise ValueError("Shopify app credentials are required to fetch access token.")

    payload = {"client_id": client_id, "client_secret": client_secret}
    if code:
        payload["code"] = code
    else:
        payload["grant_type"] = "client_credentials"

    if redirect_uri:
        payload["redirect_uri"] = redirect_uri

    with httpx.Client(timeout=timeout) as client:
        response = client.post(
            f"https://{store_code}.myshopify.com/admin/oauth/access_token",
            json=payload,
        )
        response.raise_for_status()
        data = response.json()
        access_token = data["access_token"]
        ttl = int(data.get("expires_in") or timeout)
        cache.set(cache_key, access_token, timeout=ttl)
        return access_token


def get_admin_graphql_url(store_code, api_version=GRAPHQL_API_VERSION):
    """Build the admin GraphQL endpoint URL for a Shopify store."""
    return f"https://{store_code}.myshopify.com/admin/api/{api_version}/graphql.json"


def _user_errors(payload: dict, operation: str | None = None) -> list[dict]:
    """Return Shopify userErrors, or raise if `operation` is given and errors exist."""
    errors = payload.get("userErrors") or []
    if errors and operation:
        messages = "; ".join(
            ": ".join([",".join(err.get("field") or []), err.get("message", "")]).strip(
                ": "
            )
            for err in errors
        )
        raise ValueError(f"Shopify {operation} returned errors: {messages}")
    return errors


def ensure_webhooks(
    store_code: str,
    access_token: str,
    topics: Iterable[ShopifyWebhookTopics],
    callback_url: str,
    *,
    api_version: str = GRAPHQL_API_VERSION,
    timeout: float = SHOPIFY_API_TIMEOUT,
) -> list[tuple[dict, bool]]:
    """Ensure a webhook exists for each topic at callback_url. Returns (webhook, created) per topic."""
    endpoint = (
        f"https://{store_code}.myshopify.com/admin/api/{api_version}/webhooks.json"
    )
    headers = {"X-Shopify-Access-Token": access_token}
    topic_list = list(
        dict.fromkeys(
            topic.value if isinstance(topic, ShopifyWebhookTopics) else topic
            for topic in topics
        )
    )
    results: list[tuple[dict, bool]] = []

    with httpx.Client(timeout=timeout) as client:
        response = client.get(endpoint, headers=headers, params={"limit": 250})
        response.raise_for_status()
        existing_by_key = {
            (webhook.get("topic"), webhook.get("address")): webhook
            for webhook in response.json().get("webhooks", [])
        }

        for topic in topic_list:
            found = existing_by_key.get((topic, callback_url))
            if found:
                results.append((found, False))
                continue

            create_response = client.post(
                endpoint,
                headers=headers,
                json={
                    "webhook": {
                        "topic": topic,
                        "address": callback_url,
                        "format": "json",
                    }
                },
            )
            create_response.raise_for_status()
            payload = create_response.json()
            webhook = payload.get("webhook", payload)
            existing_by_key[(topic, callback_url)] = webhook
            results.append((webhook, True))

    return results


def delete_webhooks(
    store_code: str,
    access_token: str,
    topics: Iterable[ShopifyWebhookTopics],
    callback_url: str | None = None,
    *,
    api_version: str = GRAPHQL_API_VERSION,
    timeout: float = SHOPIFY_API_TIMEOUT,
) -> list[dict]:
    """Delete webhooks matching topics (and callback_url if given). Returns deleted webhook payloads."""
    list_endpoint = (
        f"https://{store_code}.myshopify.com/admin/api/{api_version}/webhooks.json"
    )
    headers = {"X-Shopify-Access-Token": access_token}
    topic_set = {
        topic.value if isinstance(topic, ShopifyWebhookTopics) else topic
        for topic in topics
    }
    deleted: list[dict] = []

    with httpx.Client(timeout=timeout) as client:
        response = client.get(list_endpoint, headers=headers, params={"limit": 250})
        response.raise_for_status()
        for webhook in response.json().get("webhooks", []):
            if webhook.get("topic") not in topic_set:
                continue
            if callback_url and webhook.get("address") != callback_url:
                continue
            webhook_id = webhook.get("id")
            if not webhook_id:
                continue
            delete_response = client.delete(
                f"https://{store_code}.myshopify.com/admin/api/{api_version}/webhooks/{webhook_id}.json",
                headers=headers,
            )
            delete_response.raise_for_status()
            deleted.append(webhook)

    return deleted


def normalize_store_code(store_code: str) -> str:
    store = (store_code or "").strip().lower()
    suffix = ".myshopify.com"
    if store.endswith(suffix):
        store = store[: -len(suffix)]
    return store


SHOPIFY_WEBHOOK_SUBSCRIPTIONS = (
    # (ShopifyWebhookTopics.INVENTORY_UPDATE, SHOPIFY_INVENTORY_WEBHOOK_URL),
    (ShopifyWebhookTopics.ORDERS_CREATE, SHOPIFY_ORDER_WEBHOOK_URL),
)


def sync_store_webhooks(
    store_code: str,
    *,
    enabled: bool,
    access_token: str | None = None,
) -> None:
    """Register or remove inventory and order webhooks for a store."""
    store = normalize_store_code(store_code)
    if not store:
        return
    token = access_token or get_access_token(store)
    action = ensure_webhooks if enabled else delete_webhooks
    for topic, callback_url in SHOPIFY_WEBHOOK_SUBSCRIPTIONS:
        action(store, token, topics=[topic], callback_url=callback_url)


def _parse_inventory_locations(inventory_item_node: dict | None) -> list[dict]:
    """
    Shopify nests inventory levels under inventoryItem.inventoryLevels.edges.
    Normalize that payload for downstream parsing.
    """
    if not inventory_item_node:
        return []

    edges = (inventory_item_node.get("inventoryLevels") or {}).get("edges") or []
    locations: list[dict] = []
    for edge in edges:
        edge_node = edge.get("node") or {}
        location_node = edge_node.get("location") or {}
        location_name = (
            location_node.get("name") or location_node.get("id") or "Shopify Location"
        )
        quantity = 0
        quantities = edge_node.get("quantities") or []
        fallback_quantity = None
        for qty_entry in quantities:
            entry_name = (qty_entry.get("name") or "").lower()
            try:
                entry_quantity = int(qty_entry.get("quantity") or 0)
            except (TypeError, ValueError):
                entry_quantity = 0
            if entry_name == SHOPIFY_DEFAULT_QUANTITY_STATE:
                quantity = max(entry_quantity, 0)
                fallback_quantity = None
                break
            if fallback_quantity is None:
                fallback_quantity = max(entry_quantity, 0)
        if fallback_quantity is not None:
            quantity = fallback_quantity

        locations.append(
            {
                "shopifyObjectId": location_node.get("id"),
                "location": location_name,
                "quantity": quantity,
            }
        )
    return locations


def _fetch_inventory_locations_for_item_ids(
    store_code: str,
    access_token: str,
    inventory_item_ids: list[str],
    *,
    api_version: str = GRAPHQL_API_VERSION,
    timeout: float = SHOPIFY_API_TIMEOUT,
    chunk_size: int = SHOPIFY_INVENTORY_ITEM_CHUNK_SIZE,
) -> dict[str, list[dict]]:
    """
    Fetch inventory location data for multiple inventory items in manageable chunks
    to avoid hitting Shopify's query cost limits.
    """
    if not inventory_item_ids:
        return {}

    unique_ids = list(dict.fromkeys(inventory_item_ids))
    location_map: dict[str, list[dict]] = {}
    query = """
        query GetInventoryLocations($ids: [ID!]!, $first: Int!, $quantityNames: [String!]!) {
            nodes(ids: $ids) {
                ... on InventoryItem {
                    id
                    inventoryLevels(first: $first) {
                        edges {
                            node {
                                location { id name }
                                quantities(names: $quantityNames) {
                                    name
                                    quantity
                                }
                            }
                        }
                    }
                }
            }
        }
    """

    with httpx.Client(timeout=timeout) as client:
        for start in range(0, len(unique_ids), max(1, chunk_size)):
            chunk = unique_ids[start : start + chunk_size]
            variables = {
                "ids": chunk,
                "first": SHOPIFY_INVENTORY_LEVELS_PAGE_SIZE,
                "quantityNames": [SHOPIFY_DEFAULT_QUANTITY_STATE],
            }
            data = _execute_graphql(
                client=client,
                store_code=store_code,
                query=query,
                variables=variables,
                api_version=api_version,
            )
            for node in data.get("nodes", []):
                if not node or node.get("__typename") == "QueryRoot":
                    continue
                node_id = node.get("id")
                if not node_id:
                    continue
                locations = _parse_inventory_locations(node)
                location_map[node_id] = locations

    return location_map


def list_shopify_locations(
    store_code: str,
    access_token: str = "",
    *,
    limit: int = 50,
    api_version: str = GRAPHQL_API_VERSION,
    timeout: float = SHOPIFY_API_TIMEOUT,
) -> list[ShopifyInventoryLocation]:
    """Fetch all Shopify locations (id + name) for a store."""
    locations: list[ShopifyInventoryLocation] = []
    cursor: str | None = None
    page_size = max(1, min(limit, 50))

    GET_ALL_LOCATIONS_QUERY = """
    query GetAllLocations(
    $first: Int = 50
    $after: String
    $includeInactive: Boolean = true
    $includeLegacy: Boolean = true
    ) {
    locations(
        first: $first
        after: $after
        includeInactive: $includeInactive
        includeLegacy: $includeLegacy
    ) {
        edges {
        cursor
        node {
            id
            name
            activatable
            isActive
            address {
            formatted
            }
        }
        }
        pageInfo {
        hasNextPage
        endCursor
        }
    }
    }
    """
    with httpx.Client(timeout=timeout) as client:
        while True:
            data = _execute_graphql(
                client=client,
                store_code=store_code,
                access_token=access_token,
                query=GET_ALL_LOCATIONS_QUERY,
                variables={"first": page_size, "after": cursor},
                api_version=api_version,
            )
            payload = data.get("locations") or {}
            edges = payload.get("edges") or []
            for edge in edges:
                node = edge.get("node") or {}
                location_id = node.get("id")
                if not location_id:
                    continue
                locations.append(
                    ShopifyInventoryLocation.model_validate(
                        {
                            "shopifyObjectId": location_id,
                            "location": node.get("name") or location_id,
                        },
                        from_attributes=True,
                    )
                )

            page_info = payload.get("pageInfo") or {}
            if not page_info.get("hasNextPage"):
                break
            cursor = page_info.get("endCursor")
            if not cursor:
                break

    return locations


def fetch_product_for_inventory_item(
    store_code: str,
    access_token: str,
    inventory_item_id: str | int,
    *,
    api_version: str = GRAPHQL_API_VERSION,
    timeout: float = SHOPIFY_API_TIMEOUT,
) -> ShopifyProduct:
    """
    Fetch the parent product (and variant) for a given inventory item id.
    """
    inventory_gid = f"gid://shopify/InventoryItem/{inventory_item_id}"
    query = """
        query($id: ID!) {{
            inventoryItem(id: $id) {{
                id
                sku
                inventoryLevels(first: {levels_limit}) {{
                    edges {{
                        node {{
                            location {{ id name }}
                            quantities(names: ["available"]) {{
                                name
                                quantity
                            }}
                        }}
                    }}
                }}
                variant {{
                    id
                    title
                    sku
                    price
                    inventoryQuantity
                    inventoryItem {{ id }}
                    product {{
                        id
                        title
                        totalInventory
                        category {{ name }}
                    }}
                }}
            }}
        }}
    """.format(levels_limit=SHOPIFY_INVENTORY_LEVELS_PAGE_SIZE)

    with httpx.Client(timeout=timeout) as client:
        data = _execute_graphql(
            client=client,
            store_code=store_code,
            query=query,
            variables={"id": inventory_gid},
            api_version=api_version,
        )

    item = data.get("inventoryItem") or {}
    variant_node = item.get("variant")
    if not variant_node:
        raise ValueError("No variant found for inventory item.")

    product_node = variant_node.get("product")
    if not product_node:
        raise ValueError("No product found for variant.")

    inventory_locations = _parse_inventory_locations(item)
    inventory_item_id = item.get("id")
    variant_payload = {
        **variant_node,
        "inventoryLocations": inventory_locations,
        "inventoryItemId": inventory_item_id,
    }
    variant = ShopifyVariant.model_validate(variant_payload, from_attributes=True)
    shopify_product = ShopifyProduct.model_validate(
        {
            "id": product_node["id"],
            "title": product_node["title"],
            "totalInventory": product_node.get("totalInventory"),
            "category": product_node.get("category"),
            "variants": [variant],
        },
        from_attributes=True,
    )

    return shopify_product


def _execute_graphql(
    client: httpx.Client,
    store_code: str,
    query: str,
    access_token: str = "",
    variables: Optional[Dict] = None,
    api_version: str = GRAPHQL_API_VERSION,
) -> Dict:
    """Execute a Shopify GraphQL request and return the JSON payload."""
    access_token = access_token or get_access_token(store_code)
    response = client.post(
        get_admin_graphql_url(store_code, api_version),
        headers={"X-Shopify-Access-Token": access_token},
        json={"query": query, "variables": variables or {}},
    )
    response.raise_for_status()
    payload = response.json()
    logger.info(f"Shopify GraphQL response: {payload}")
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
    api_version: str = GRAPHQL_API_VERSION,
    timeout: float = SHOPIFY_API_TIMEOUT,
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
                        variants(first: 100) {
                            edges {
                                node {
                                    id
                                    title
                                    sku
                                    price
                                    inventoryQuantity
                                    inventoryItem {
                                        id
                                    }
                                }
                            }
                        }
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
            client=client,
            store_code=store_code,
            query=query,
            variables=variables,
            api_version=api_version,
        )

    products_data = data["products"]["edges"]
    inventory_item_ids: list[str] = []
    for edge in products_data:
        variants_edges = edge.get("node", {}).get("variants", {}).get("edges", [])
        for variant_edge in variants_edges:
            inventory_item = variant_edge["node"].get("inventoryItem") or {}
            inventory_item_id = inventory_item.get("id")
            if inventory_item_id:
                inventory_item_ids.append(inventory_item_id)

    location_map = _fetch_inventory_locations_for_item_ids(
        store_code,
        access_token,
        inventory_item_ids,
        api_version=api_version,
    )

    products = []
    for edge in products_data:
        node = edge["node"]
        variants_edges = node.get("variants", {}).get("edges", [])
        variants_payload = []
        for variant_edge in variants_edges:
            variant_node = variant_edge["node"]
            inventory_item = variant_node.get("inventoryItem") or {}
            inventory_item_id = inventory_item.get("id")
            inventory_locations = (
                location_map.get(inventory_item_id, []) if inventory_item_id else []
            )
            variant_payload = {
                **variant_node,
                "inventoryLocations": inventory_locations,
                "inventoryItemId": inventory_item_id,
            }
            variants_payload.append(variant_payload)

        product_payload = {
            **node,
            "variants": variants_payload,
        }
        products.append(
            ShopifyProduct.model_validate(product_payload, from_attributes=True)
        )

    page_info = data["products"]["pageInfo"]
    next_cursor = page_info["endCursor"] if page_info["hasNextPage"] else None
    return products, next_cursor


def iter_products(
    store_code: str,
    access_token: str,
    *,
    limit: int = 100,
    api_version: str = GRAPHQL_API_VERSION,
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


def create_shopify_product(
    *,
    product,
    variants: list,
    store_code: str,
    access_token: str,
    api_version: str = GRAPHQL_API_VERSION,
    timeout: float = SHOPIFY_API_TIMEOUT,
) -> dict:
    """
    Create a product in Shopify, then upsert variants, returning identifiers.
    """
    create_product_mutation = """
    mutation CreateProduct($input: ProductInput!) {
      productCreate(input: $input) {
        product {
          id
          variants(first: 100) {
            nodes { id sku price inventoryItem { id } }
          }
        }
        userErrors { field message }
      }
    }
    """

    def _normalize_variant(node: dict) -> dict:
        return {
            "id": node.get("id"),
            "sku": node.get("sku") or "",
            "inventory_item_id": (node.get("inventoryItem") or {}).get("id"),
        }

    def _variant_input_for(target) -> dict:
        option_value = (
            getattr(target, "name", "")
            or getattr(product, "name", "")
            or "Default Title"
        )
        variant_input = {
            "sku": getattr(target, "sku", "") or "",
            "options": [option_value],
            "inventoryManagement": "SHOPIFY",
        }
        price = getattr(target, "unit_price", None)
        if price is not None:
            variant_input["price"] = str(price)
        return variant_input

    product_input: dict = {
        "title": getattr(product, "name", ""),
    }
    category = getattr(product, "category", None)
    if category:
        product_input["productType"] = category
    targets = variants or [product]

    with httpx.Client(timeout=timeout) as client:
        data = _execute_graphql(
            client=client,
            store_code=store_code,
            query=create_product_mutation,
            variables={"input": product_input},
            api_version=api_version,
        )

        payload = data.get("productCreate") or {}
        _user_errors(payload, "productCreate")

        product_node = payload.get("product") or {}
        product_id = product_node.get("id")
        variant_nodes = (product_node.get("variants") or {}).get("nodes") or []
        normalized_variants: list[dict] = []

        if variants:
            default_variant_id = variant_nodes[0].get("id") if variant_nodes else None
            if default_variant_id:
                delete_variant_mutation = """
                mutation DeleteVariant($id: ID!) {
                  productVariantDelete(id: $id) {
                    deletedProductVariantId
                    userErrors { field message }
                  }
                }
                """
                delete_data = _execute_graphql(
                    client=client,
                    store_code=store_code,
                    access_token=access_token,
                    query=delete_variant_mutation,
                    variables={"id": default_variant_id},
                    api_version=api_version,
                )
                delete_payload = delete_data.get("productVariantDelete") or {}
                _user_errors(delete_payload, "productVariantDelete")

            bulk_create_mutation = """
            mutation CreateVariants($productId: ID!, $variants: [ProductVariantsBulkInput!]!) {
              productVariantsBulkCreate(productId: $productId, variants: $variants) {
                productVariants { id sku price inventoryItem { id } }
                userErrors { field message }
              }
            }
            """
            variant_inputs = [_variant_input_for(target) for target in targets]
            create_data = _execute_graphql(
                client=client,
                store_code=store_code,
                access_token=access_token,
                query=bulk_create_mutation,
                variables={"productId": product_id, "variants": variant_inputs},
                api_version=api_version,
            )
            create_payload = create_data.get("productVariantsBulkCreate") or {}
            _user_errors(create_payload, "productVariantsBulkCreate")
            for variant_node in create_payload.get("productVariants") or []:
                normalized_variants.append(_normalize_variant(variant_node))
        else:
            normalized_variants = [_normalize_variant(node) for node in variant_nodes]

        if len(normalized_variants) < len(targets):
            raise ValueError(
                f"Shopify did not return expected variant identifiers "
                f"({len(normalized_variants)}/{len(targets)}) for product {product.pk or product.name}"
            )

        # Ensure inventory items are tracked (REST fallback to avoid schema issues)
        for variant in normalized_variants:
            inventory_item_id = variant.get("inventory_item_id")
            if not inventory_item_id:
                continue
            try:
                rest_endpoint = f"https://{store_code}.myshopify.com/admin/api/{api_version}/inventory_items/{inventory_item_id.split('/')[-1]}.json"
                rest_payload = {
                    "inventory_item": {"id": inventory_item_id, "tracked": True}
                }
                rest_headers = {
                    "X-Shopify-Access-Token": access_token,
                    "Content-Type": "application/json",
                }
                rest_resp = httpx.put(
                    rest_endpoint,
                    json=rest_payload,
                    headers=rest_headers,
                    timeout=timeout,
                )
                rest_resp.raise_for_status()
            except Exception as exc:
                logger.warning(
                    "Failed to mark inventory item %s as tracked for product %s: %s",
                    inventory_item_id,
                    product.pk or product.name,
                    exc,
                )

    return {"product_id": product_id, "variants": normalized_variants}


def _find_by_shopify_id(client: "ClientUser", shopify_id: str, store_code: str):
    from inventory.models import Product

    product = Product.objects.filter(
        client=client,
        shopify_integration__contains={"id": shopify_id},
    ).first()
    if product:
        return product
    return Product.objects.filter(
        client=client,
        shopify_integration__contains={store_code: {"id": shopify_id}},
    ).first()


def sync_product_to_inventory(
    shopify_product: ShopifyProduct,
    store_code: str,
    *,
    client: "ClientUser",
):
    """Create or update a Product for the provided client from Shopify data."""
    from django.utils import timezone

    from inventory.models import Product

    now_iso = timezone.now().isoformat()
    integration_key = {
        "id": shopify_product.shopify_object_id,
        "last_sync_at": now_iso,
    }

    product = _find_by_shopify_id(client, shopify_product.shopify_object_id, store_code)

    if product:
        product.name = shopify_product.name
        product.category = shopify_product.category or ""
        product.shopify_integration = integration_key
        product.save(
            update_fields=[
                "name",
                "category",
                "shopify_integration",
                "updated_at",
            ]
            if hasattr(product, "updated_at")
            else ["name", "category", "shopify_integration"]
        )
    else:
        product = Product.objects.create(
            client=client,
            name=shopify_product.name,
            quantity=shopify_product.quantity,
            category=shopify_product.category or "",
            shopify_integration=integration_key,
        )

    return product


def sync_product_with_variants(
    shopify_product: ShopifyProduct,
    store_code: str,
    *,
    client: "ClientUser",
):
    """Upsert a Shopify product and variants for a particular client."""
    from django.utils import timezone

    from inventory.models import Product

    parent = sync_product_to_inventory(shopify_product, store_code, client=client)
    now_iso = timezone.now().isoformat()
    synced_variants = []

    for variant in shopify_product.variants:
        integration_data = {
            "id": variant.shopify_object_id,
            "inventory_item_id": variant.inventory_item_id,
            "last_sync_at": now_iso,
        }

        variant_obj = _find_by_shopify_id(client, variant.shopify_object_id, store_code)

        if not variant_obj and variant.sku:
            variant_obj = Product.objects.filter(
                client=client,
                sku=variant.sku,
                parent=parent,
            ).first()

        if variant_obj:
            variant_obj.name = variant.name
            variant_obj.parent = parent
            variant_obj.sku = variant.sku or variant_obj.sku
            variant_obj.quantity = variant.quantity
            variant_obj.category = parent.category
            variant_obj.shopify_integration = integration_data

            update_fields = [
                "name",
                "parent",
                "sku",
                "category",
                "shopify_integration",
            ]

            if variant.price is not None:
                variant_obj.unit_price = variant.price
                update_fields.append("unit_price")

            if hasattr(variant_obj, "updated_at"):
                update_fields.append("updated_at")

            variant_obj.save(update_fields=update_fields)
        else:
            variant_obj = Product.objects.create(
                client=client,
                name=variant.name,
                parent=parent,
                sku=variant.sku or "",
                quantity=variant.quantity,
                unit_price=variant.price,
                category=parent.category,
                shopify_integration=integration_data,
            )

        synced_variants.append(variant_obj)
        _sync_inventory_locations(
            variant_obj,
            variant.inventory_locations,
            store_code=store_code,
        )

    return parent, synced_variants


def _sync_inventory_locations(
    product,
    inventory_locations: List[ShopifyInventoryLocation],
    *,
    store_code: str,
):
    """Upsert Shopify inventory using StockMovement so product.quantity follows locations."""
    from django.utils import timezone

    from inventory.constants import MovementTypeChoices, SourceChoices
    from inventory.models import InventoryLocation, Location, StockMovement

    now_iso = timezone.now().isoformat()
    default_location = Location.get_default_location()

    entries: list[dict] = []
    total_quantity = 0

    for loc in inventory_locations or []:
        location_name = (loc.location or default_location).strip() or default_location
        quantity = max(int(loc.quantity or 0), 0)
        total_quantity += quantity
        entries.append(
            {
                "id": loc.shopify_object_id,
                "store_code": store_code,
                "last_sync_at": now_iso,
                "location_name": location_name,
                "quantity": quantity,
            }
        )

    if not entries:
        total_quantity = product.quantity

    existing_locations = list(
        InventoryLocation.objects.filter(product=product).select_related("location")
    )
    current_total = sum(loc.quantity for loc in existing_locations)
    delta = total_quantity - current_total

    # Preserve non-Shopify locations with zero delta so StockMovement does not delete them.
    location_changes: list[InventoryLocation] = [
        InventoryLocation(
            product=product,
            location=default_location,
            quantity_delta=delta,
            shopify_integration=entries,
        )
    ]
    for existing in existing_locations:
        if existing.location_id == default_location.id:
            continue
        if existing.shopify_integration:
            # keep parity with previous behavior: drop stale Shopify-linked locations
            continue
        location_changes.append(
            InventoryLocation(
                product=product,
                location=existing.location,
                quantity_delta=0,
                shopify_integration=existing.shopify_integration,
            )
        )

    StockMovement(
        product=product,
        movement_type=MovementTypeChoices.ADJUSTMENT,
        source=SourceChoices.SHOPIFY,
        note="Shopify inventory sync",
        quantity_before=current_total,
        quantity_delta=delta,
        quantity_after=total_quantity,
        location_changes=location_changes,
    ).save(update_shopify_locations=False)


def adjust_inventory_level(
    store_code: str,
    access_token: str,
    inventory_item_id: str | int,
    location_id: str | int,
    delta: int,
    reason: Literal[
        "correction",
        "cycle_count_available",
        "damaged",
        "movement_canceled",
        "movement_created",
        "movement_received",
        "movement_updated",
        "other",
        "promotion",
        "quality_control",
        "received",
        "reservation_created",
        "reservation_deleted",
        "reservation_updated",
        "restock",
        "safety_stock",
        "shrinkage",
    ] = "correction",
    *,
    api_version: str = GRAPHQL_API_VERSION,
    timeout: float = SHOPIFY_API_TIMEOUT,
):
    """Adjust available inventory for an item at a location by `delta`."""
    mutation = """
    mutation inventoryAdjustQuantities($input: InventoryAdjustQuantitiesInput!) {
    inventoryAdjustQuantities(input: $input) {
        userErrors { field message }
        inventoryAdjustmentGroup {
        createdAt
        reason
        referenceDocumentUri
        changes { name delta }
        }
    }
    }
    """

    variables = {
        "input": {
            "reason": reason,
            "name": "available",
            "referenceDocumentUri": "logistics://some.warehouse/take/2023-01/13",
            "changes": [
                {
                    "delta": delta,
                    "inventoryItemId": inventory_item_id,
                    "locationId": location_id,
                }
            ],
        }
    }
    with httpx.Client(timeout=timeout) as client:
        data = _execute_graphql(
            client=client,
            store_code=store_code,
            query=mutation,
            variables=variables,
            api_version=api_version,
        )
        return data


def _activate_inventory_item_at_location(
    client: httpx.Client,
    store_code: str,
    access_token: str,
    inventory_item_id: str,
    location_id: str,
    available: int | None = 0,
    *,
    api_version: str = GRAPHQL_API_VERSION,
) -> dict | None:
    """
    Connect an inventory item to a Shopify location so quantities can be set.
    """
    mutation = """
    mutation inventoryActivate($inventoryItemId: ID!, $locationId: ID!, $available: Int) {
      inventoryActivate(
        inventoryItemId: $inventoryItemId,
        locationId: $locationId,
        available: $available
      ) {
        inventoryLevel {
          id
          quantities(names: ["available"]) { name quantity }
          item { id }
          location { id }
        }
        userErrors { field message }
      }
    }
    """
    data = _execute_graphql(
        client=client,
        store_code=store_code,
        access_token=access_token,
        query=mutation,
        variables={
            "inventoryItemId": inventory_item_id,
            "locationId": location_id,
            "available": available,
        },
        api_version=api_version,
    )

    payload = data.get("inventoryActivate") or {}
    _user_errors(payload, "inventoryActivate")
    return payload.get("inventoryLevel")


def set_inventory_quantities(
    store_code: str,
    quantities: list[dict],
    name: str = SHOPIFY_DEFAULT_QUANTITY_STATE,
    reason: Literal[
        "correction",
        "cycle_count_available",
        "damaged",
        "movement_canceled",
        "movement_created",
        "movement_received",
        "movement_updated",
        "other",
        "promotion",
        "quality_control",
        "received",
        "reservation_created",
        "reservation_deleted",
        "reservation_updated",
        "restock",
        "safety_stock",
        "shrinkage",
    ] = "correction",
    reference_document_uri: str | None = None,
    *,
    access_token: str = "",
    api_version: str = GRAPHQL_API_VERSION,
    timeout: float = SHOPIFY_API_TIMEOUT,
    activate_missing_locations: bool = True,
):
    """
    Hard-set inventory quantities for multiple item/location pairs in one call.
    `quantities` should match Shopify's InventorySetQuantityInput entries, e.g.:
    [
        {
            "inventoryItemId": "...",
            "locationId": "...",
            "quantity": 11,
            "compareQuantity": 1,
        }
    ]
    """
    if not quantities:
        raise ValueError("quantities must contain at least one entry")

    mutation = """
    mutation inventorySetQuantities($input: InventorySetQuantitiesInput!) {
      inventorySetQuantities(input: $input) {
        userErrors { field message }
        inventoryAdjustmentGroup {
          createdAt
          reason
          referenceDocumentUri
          changes { name delta }
        }
      }
    }
    """

    input_payload: dict = {
        "name": name,
        "reason": reason,
        "ignoreCompareQuantity": True,
        "quantities": quantities,
    }
    if reference_document_uri:
        input_payload["referenceDocumentUri"] = reference_document_uri

    with httpx.Client(timeout=timeout) as client:
        data = _execute_graphql(
            client=client,
            store_code=store_code,
            query=mutation,
            variables={"input": input_payload},
            api_version=api_version,
        )
    result = data.get("inventorySetQuantities") or {}
    user_errors = _user_errors(result)
    if user_errors:
        missing_pairs = []
        if activate_missing_locations:
            seen_pairs = set()
            for err in user_errors:
                message = (err.get("message") or "").lower()
                if "not stocked at the location" not in message:
                    continue
                try:
                    idx = int((err.get("field") or [])[2])
                except Exception:
                    idx = None
                if idx is None or idx >= len(quantities):
                    continue
                quantity = quantities[idx] or {}
                pair = (
                    quantity.get("inventoryItemId"),
                    quantity.get("locationId"),
                )
                if all(pair) and pair not in seen_pairs:
                    seen_pairs.add(pair)
                    missing_pairs.append(pair)

        if missing_pairs:
            token = access_token or get_access_token(store_code)
            with httpx.Client(timeout=timeout) as client:
                for inventory_item_id, location_id in missing_pairs:
                    try:
                        _activate_inventory_item_at_location(
                            client=client,
                            store_code=store_code,
                            access_token=token,
                            inventory_item_id=inventory_item_id,
                            location_id=location_id,
                            api_version=api_version,
                        )
                    except Exception as exc:
                        logger.warning(
                            "Failed to activate inventory item %s at location %s: %s",
                            inventory_item_id,
                            location_id,
                            exc,
                        )
            return set_inventory_quantities(
                store_code=store_code,
                quantities=quantities,
                name=name,
                reason=reason,
                reference_document_uri=reference_document_uri,
                access_token=token,
                api_version=api_version,
                timeout=timeout,
                activate_missing_locations=False,
            )
        raise ValueError(f"Shopify user errors: {user_errors}")
    return result


def set_product_on_shopify(store_code: str, product: ProductSetData):
    variables = {
        "synchronous": True,
        "productSet": {
            "title": product.name,
            "metafields": [
                {
                    "namespace": "LFB_SCOUT",
                    "key": "product_id",
                    "type": "single_line_text_field",
                    "value": str(product.id),
                }
            ],
            "productOptions": [
                {
                    "name": "Title",
                    "position": 1,
                    "values": [{"name": item.name} for item in product.variants],
                }
            ],
            "variants": [
                {
                    "optionValues": [
                        {
                            "optionName": "Title",
                            "name": item.name,
                        }
                    ],
                    "metafields": [
                        {
                            "namespace": "LFB_SCOUT",
                            "key": "variant_id",
                            "type": "single_line_text_field",
                            "value": str(item.id),
                        }
                    ],
                    "price": str(item.unit_price),
                    "inventoryItem": {"sku": item.sku or "", "tracked": True},
                    "inventoryQuantities": [
                        {
                            "locationId": inv_quantity.location_id,
                            "name": "available",
                            "quantity": inv_quantity.quantity,
                        }
                        for inv_quantity in item.inventory_quantities
                    ],
                }
                for item in product.variants
            ],
        },
    }

    res = _execute_graphql(
        client=httpx.Client(),
        store_code=store_code,
        query=PRODUCT_SET_MUTATION,
        variables=variables,
    )
    return res


def simplify_product_set_data(data: dict) -> dict:
    product = data.get("productSet", {}).get("product", {})

    result = {
        "product_id": product.get("id"),
        "lfb_product_id": (product.get("lfb_scout") or {}).get("value"),
        "variants": [],
    }

    for v_edge in product.get("variants", {}).get("edges", []):
        variant = v_edge.get("node", {})
        inventory_item = variant.get("inventoryItem", {})
        item_id = inventory_item.get("id")

        variant_entry = {
            "variant_id": variant.get("id"),
            "lfb_variant_id": (variant.get("lfb_scout") or {}).get("value"),
            "item_id": item_id,
            "locations": [],
        }

        for l_edge in inventory_item.get("inventoryLevels", {}).get("edges", []):
            level = l_edge.get("node", {})
            location = level.get("location", {})
            for qty in level.get("quantities", []):
                variant_entry["locations"].append(
                    {
                        "location_id": location.get("id"),
                        "location_name": location.get("name"),
                        "quantity": qty.get("quantity"),
                    }
                )

        result["variants"].append(variant_entry)

    return result


def invoke_shopify_graphql(
    store_code: str,
    query: str,
    access_token: str = "",
    variables: Optional[Dict] = None,
) -> Dict:
    """Execute a Shopify GraphQL request and return the JSON payload."""

    with httpx.Client(timeout=SHOPIFY_API_TIMEOUT) as client:
        access_token = access_token or get_access_token(store_code)
        response = client.post(
            get_admin_graphql_url(store_code),
            headers={"X-Shopify-Access-Token": access_token},
            json={"query": query, "variables": variables or {}},
        )
        response.raise_for_status()
        payload = response.json()
        logger.info(f"Shopify GraphQL response: {payload}")
        if payload.get("errors"):
            raise httpx.HTTPStatusError(
                message=str(payload["errors"]),
                request=response.request,
                response=response,
            )
        return payload["data"]
