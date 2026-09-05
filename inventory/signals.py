import logging

from django.db import transaction
from django.db.models.signals import post_migrate, post_save
from django.dispatch import receiver

from inventory.integration.shopify import normalize_store_code, sync_store_webhooks
from inventory.integration.shopify.services import ShopifyInventoryService
from inventory.models import InventoryLocation, Location
from user.constants import UserRoleChoices
from user.models import ClientUser, User

logger = logging.getLogger(__name__)


@receiver(post_migrate)
def ensure_default_location(sender, app_config, **kwargs):
    if app_config.label != "inventory":
        return
    using = kwargs.get("using")
    Location.objects.using(using).get_or_create(name="Unassigned")


def _safe_sync(store: str, enabled: bool, user_id):
    try:
        sync_store_webhooks(store, enabled=enabled)
    except Exception:
        logger.exception(
            "Failed to sync Shopify webhooks for user %s (store=%s enabled=%s)",
            user_id,
            store,
            enabled,
        )


@receiver(post_save, sender=User)
@receiver(post_save, sender=ClientUser)
def sync_shopify_webhooks_on_client_save(sender, instance, created, **kwargs):
    store = normalize_store_code(instance.shopify_store_code or "")
    if instance.role != UserRoleChoices.CLIENT or not store:
        return
    enabled = bool(instance.is_shopify_inventory)
    transaction.on_commit(
        lambda: _safe_sync(store, enabled=enabled, user_id=instance.pk)
    )


@receiver(post_save, sender=InventoryLocation)
def push_shopify_inventory_from_scout_on_inventory_location_save(
    sender, instance, created, **kwargs
):
    if instance.product.shopify_integration and instance.shopify_integration:
        shopify_store_code = (
            instance.product.company.shopify_store_code
            or instance.client.company.shopify_store_code
        )
        ShopifyInventoryService.push_shopify_inventory_from_scout(
            inventory_locations=[instance],
            shopify_store_code=shopify_store_code,
        )
