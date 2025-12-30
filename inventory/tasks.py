import asyncio
import logging
from celery import shared_task
from django.utils import timezone

from inventory.integration.shopify import (
    ProductSetData,
    simplify_product_set_data,
    set_product_on_shopify,
)
from inventory.models import Product


logger = logging.getLogger(__name__)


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
    result = await asyncio.to_thread(
        set_product_on_shopify, store_code=store_code, product=product_data
    )
    await _complete_shopify_integration_on_product_set(
        store_code=store_code, data=result
    )


async def _complete_shopify_integration_on_product_set(store_code, data):
    """
        example data = {'productOperation': {'product': {'id': 'gid://shopify/Product/10192831512898',
           'lfb_product_id': {'value': '1'},
           'variants': {'edges': [{'node': {'id': 'gid://shopify/ProductVariant/51749435343170',
               'lfb_variant_id': {'value': '11'},
               'inventoryItem': {'id': 'gid://shopify/InventoryItem/53814606299458',
               'inventoryLevels': {'edges': [{'node': {'location': {'id': 'gid://shopify/Location/111206629698',
                   'name': 'Shop location'},
                   'quantities': [{'quantity': 50}]}}]}}}}]}}}}

        example simplified_data = {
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
    simplified_data = simplify_product_set_data(data)
    if not simplified_data:
        logger.warning("Shopify sync returned no data to persist for %s", store_code)
        return

    now = timezone.now().isoformat()
    if lfb_product_id := simplified_data.get("lfb_product_id"):
        product = await Product.objects.aget(id=lfb_product_id)
        integration_data = (
            product.shopify_integration
            if isinstance(product.shopify_integration, dict)
            else {}
        )
        integration_data.update(
            {
                store_code: {
                    "id": simplified_data.get("product_id"),
                    "last_synced_at": now,
                }
            }
        )
        product.shopify_integration = integration_data
        await product.asave(update_fields=["shopify_integration"])

        for variant_data in simplified_data.get("variants", []):
            lfb_variant_id = variant_data.get("lfb_variant_id")
            if not lfb_variant_id:
                logger.warning("Skipping variant update with missing lfb_variant_id")
                continue

            try:
                variant = await Product.objects.aget(id=lfb_variant_id)
            except Product.DoesNotExist:
                logger.warning(
                    "Skipping Shopify variant sync; LFB variant %s not found",
                    lfb_variant_id,
                )
                continue

            variant_integration = (
                variant.shopify_integration
                if isinstance(variant.shopify_integration, dict)
                else {}
            )
            variant_integration.update(
                {
                    store_code: {
                        "id": variant_data.get("variant_id"),
                        "last_synced_at": now,
                    }
                }
            )
            variant.shopify_integration = variant_integration
            await variant.asave(update_fields=["shopify_integration"])
