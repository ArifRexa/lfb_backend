from celery import shared_task
from django.utils import timezone

from inventory.integration.shopify import query_set_operation, simplify_product_query
from inventory.models import Product


@shared_task
async def complete_shopify_integration_on_product_set(store_code, operation_id):
    """
    simplified_data = {
        "product_id": "gid://shopify/Product/10192831512898",
        "lfb_product_id": "1",
        "variants": [
            {
                "variant_id": "gid://shopify/ProductVariant/51749435343170",
                "lfb_variant_id": "11",
                "item_id": "gid://shopify/InventoryItem/53814606299458",
                "locations": [
                    {
                        "location_id": "gid://shopify/Location/111206629698",
                        "location_name": "Shop location",
                        "quantity": 50,
                    }
                ],
            }
        ],
    }
    """

    result = query_set_operation(store_code=store_code, operation_id=operation_id)
    simplified_data = simplify_product_query(result)
    now = timezone.now()
    if lfb_product_id := simplified_data.get("lfb_product_id"):
        product = await Product.objects.aget(id=lfb_product_id)
        product.shopify_integration.update(
            {
                store_code: {
                    "id": simplified_data.get("product_id"),
                    "last_synced_at": now,
                }
            }
        )
        await product.asave(update_fields=["shopify_integration"])

        for data in simplified_data.get("variants", []):
            variant = await Product.objects.aget(id=data.get("lfb_variant_id"))
            variant.shopify_integration.update(
                {
                    store_code: {
                        "id": data.get("variant_id"),
                        "last_synced_at": now,
                    }
                }
            )
            variant.asave(update_fields=["shopify_integration"])
