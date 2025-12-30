import logging
import asyncio
from celery import shared_task
from django.utils import timezone

from inventory.integration.shopify import (
    ProductSetData,
    query_product_set_operation,
    simplify_product_query,
    set_product_on_shopify,
)
from inventory.models import Product


@shared_task(serializer="pickle")
def sync_with_shopify(store_code: str, product_data):
    """
    Accept pickled payloads from Celery and re-validate to ensure shape matches
    ProductSetData before sending to Shopify.
    """
    asyncio.run(_sync_with_shopify(store_code=store_code, product_data=product_data))


async def _sync_with_shopify(store_code: str, product_data):
    """
    Async implementation executed inside a fresh event loop so Celery doesn't drop the coroutine.
    """
    product_data = ProductSetData.model_validate(product_data)
    result = set_product_on_shopify(store_code=store_code, product=product_data)
    await _complete_shopify_integration_on_product_set(
        store_code=store_code,
        operation_id=result.get("productSet", {}).get("productSetOperation").get("id"),
    )


async def _complete_shopify_integration_on_product_set(store_code, operation_id):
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

    max_attempts = 20
    wait_seconds = 3
    result = {}

    for attempt in range(max_attempts):
        result = query_product_set_operation(
            store_code=store_code, operation_id=operation_id
        )
        logging.info(
            f"FUNC: `query_product_set_operation`, ATTEMPT: {attempt}, DATA: {str(result)}"
        )
        status = result.get("productOperation", {}).get("status")
        if status == "COMPLETE":
            break
        if status in {"FAILED", "CANCELED", "REJECTED"}:
            logging.error(
                "Shopify product set operation %s failed with status %s",
                operation_id,
                status,
            )
            return

        await asyncio.sleep(wait_seconds)
    else:
        logging.error(
            "Shopify product set operation %s did not complete after %s attempts",
            operation_id,
            max_attempts,
        )
        return
    logging.info(f"FUNC: `query_product_set_operation`, DATA: {str(result)}")
    simplified_data = simplify_product_query(result)
    now = timezone.now().isoformat()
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
            await variant.asave(update_fields=["shopify_integration"])
