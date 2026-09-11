from inventory.integration.shopify import _execute_graphql, invoke_shopify_graphql
from inventory.integration.shopify.schemas import ShopifyInventoryBySkuData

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


def get_inventory_by_sku(store_code: str, sku_list: list[str]):
    sku_query = " OR ".join(f"sku:'{sku}'" for sku in sku_list)
    response = invoke_shopify_graphql(
        store_code=store_code,
        query=GET_INVENTORY_BY_SKU,
        variables={"first": max(len(sku_list), 1), "query": sku_query},
    )
    data = ShopifyInventoryBySkuData.model_validate(response)
    return data
