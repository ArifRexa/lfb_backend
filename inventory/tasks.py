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
    _sync_with_shopify(store_code=store_code, product_data=product_data)


def _sync_with_shopify(store_code: str, product_data):
    """
    Async implementation executed inside a fresh event loop so Celery doesn't drop the coroutine.
    """
    product_data = ProductSetData.model_validate(product_data)
    result = set_product_on_shopify(store_code=store_code, product=product_data)
    _complete_shopify_integration_on_product_set(store_code=store_code, data=result)


def _complete_shopify_integration_on_product_set(store_code, data):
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
        product = Product.objects.get(id=lfb_product_id)
        product.shopify_integration = {
            "id": simplified_data.get("product_id"),
            "last_sync_at": now,
        }
        product.save(update_fields=["shopify_integration"])

        for variant_data in simplified_data.get("variants", []):
            lfb_variant_id = variant_data.get("lfb_variant_id")
            if not lfb_variant_id:
                logger.warning("Skipping variant update with missing lfb_variant_id")
                continue

            try:
                variant = Product.objects.get(id=lfb_variant_id)
            except Product.DoesNotExist:
                logger.warning(
                    "Skipping Shopify variant sync; LFB variant %s not found",
                    lfb_variant_id,
                )
                continue

            variant.shopify_integration = {
                "id": variant_data.get("variant_id"),
                "inventory_item_id": variant_data.get("item_id"),
                "last_sync_at": now,
            }
            variant.save(update_fields=["shopify_integration"])


"""
Celery tasks for inventory management.

ADD TO: inventory/tasks.py (append to existing file)

CELERY BEAT CONFIG — add to app/settings.py CELERY_BEAT_SCHEDULE:
    "check-stock-levels": {
        "task": "inventory.tasks.check_stock_levels_task",
        "schedule": crontab(hour=7, minute=0),  # Run daily at 7 AM
    },
    "expire-old-quotes": {
        "task": "quoting.tasks.expire_old_quotes",
        "schedule": crontab(hour=0, minute=0),  # Run at midnight
    },
"""


@shared_task(name="inventory.tasks.check_stock_levels_task")
def check_stock_levels_task():
    """
    Daily stock level check.

    Runs via Celery beat at 7 AM daily.
    Checks all products with alert thresholds and creates
    restock tasks/notifications for anything below threshold.
    """
    from inventory.services.reorder import ReorderService

    service = ReorderService()

    # Find all low-stock products
    alerts = service.check_all_stock_levels()
    logger.info(f"Stock level check found {len(alerts)} products below threshold")

    if alerts:
        created = service.create_restock_alerts(alerts)
        logger.info(f"Created {created} new restock alerts")

    return {
        "products_checked": "all",
        "alerts_found": len(alerts),
        "alerts_created": created if alerts else 0,
    }


@shared_task(name="inventory.tasks.generate_store_reorder_email_task")
def generate_store_reorder_email_task(client_user_id: int):
    """
    Generate reorder recommendation email for a specific store/client.

    Called on-demand or via scheduled job for Hattie B's stores.
    """
    from user.models import User
    from inventory.services.reorder import ReorderService

    try:
        client_user = User.objects.get(pk=client_user_id)
    except User.DoesNotExist:
        logger.error(f"Client user {client_user_id} not found")
        return

    service = ReorderService()
    email_data = service.generate_store_reorder_email(client_user)

    logger.info(
        f"Generated reorder email for {email_data['client']}: "
        f"{email_data['items_needing_reorder']} items need reorder"
    )

    # TODO: Wire to email sending (integration.services.gmail or notification)
    return email_data
