from inventory.integration.shopify import invoke_shopify_graphql
from inventory.integration.shopify.schemas import (
    ShopifyInventoryBySkuData,
    ShopifyInventoryLocationData,
    ShopifyLocationRef,
)

"queries and mutations for shopify inventory"

GET_INVENTORY_BY_SKU = """
query GetInventoryBySku($first: Int!, $query: String!) {
  inventoryItems(first: $first, query: $query) {
    nodes {
      id
      sku
      tracked
      variant {
        id
        title
        sku
        inventoryQuantity
        product { id title totalInventory }
      }
      inventoryLevels(first: 20) {
        edges {
          node {
            location { id name }
            quantities(names: ["available", "on_hand", "committed"]) {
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
LIST_SHOPIFY_LOCATIONS = """
query ListShopifyLocations($first: Int!, $after: String) {
  locations(first: $first, after: $after, includeInactive: true) {
    nodes {
      id
      name
      isActive
    }
    pageInfo {
      hasNextPage
      endCursor
    }
  }
}
"""


def get_inventory_by_sku(store_code: str, sku_list: list[str]):
    sku_query = " OR ".join(f"sku:'{sku}'" for sku in sku_list)
    response = invoke_shopify_graphql(
        store_code=store_code,
        query=GET_INVENTORY_BY_SKU,
        variables={"first": max(len(sku_list), 1), "query": sku_query},
    )
    data = ShopifyInventoryBySkuData.model_validate(response)
    return data


def list_shopify_locations(store_code: str) -> ShopifyInventoryLocationData:
    locations: list[ShopifyLocationRef] = []
    cursor: str | None = None
    page_info = None
    while True:
        response = invoke_shopify_graphql(
            store_code=store_code,
            query=LIST_SHOPIFY_LOCATIONS,
            variables={"first": 50, "after": cursor},
        )
        page = ShopifyInventoryLocationData.model_validate(response)
        locations.extend(page.locations)
        page_info = page.page_info
        if not page_info.has_next_page or not page_info.end_cursor:
            break
        cursor = page_info.end_cursor
    return ShopifyInventoryLocationData(locations=locations, page_info=page_info)
