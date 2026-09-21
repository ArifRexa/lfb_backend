import logging

from django.db import transaction
from django.db.models.signals import post_delete, post_migrate, post_save
from django.dispatch import receiver

from inventory.integration.shopify import normalize_store_code, sync_store_webhooks
from inventory.integration.shopify.services import ShopifyInventoryService
from inventory.models import InventoryLocation, InventoryReservation, Location
from inventory.services import reservation as reservation_service
from user.constants import UserRoleChoices
from user.models import ClientUser, User

logger = logging.getLogger(__name__)


# --------------------------------------------------------------------------- #
# reservations
# --------------------------------------------------------------------------- #


@receiver(post_delete, sender=InventoryReservation)
def recompute_counters_on_reservation_delete(
    sender, instance: InventoryReservation, **kwargs
):
    """Keep location/product counters consistent when rows are deleted.

    Covers FK cascades (CO item / restock suggestion / PO item deletes) which
    bypass the service layer.
    """
    if instance.status != "active":
        return
    reservation_service.recompute_location_counters(
        [instance.inventory_location_id], product_ids=[instance.product_id]
    )


@receiver(post_save, sender="client.Order")
def sync_reservations_on_customer_order_status(sender, instance, created, **kwargs):
    if created:
        return
    old_status = getattr(instance, "_old_status", None)
    if instance.status == old_status:
        return
    reservation_service.on_co_status_change(instance, old_status)


@receiver(post_save, sender="client.OrderItem")
def sync_reservation_on_customer_order_item_save(sender, instance, **kwargs):
    """Per-item ``save()``/``create()`` paths (AI tools, quoting, admin).

    Bulk paths (serializers, restock approval) call the service explicitly.
    """
    if not instance.product_id or not instance.order_id:
        return
    reservation_service.sync_co_item_reservations(instance.order, [instance])


@receiver(post_save, sender="purchase_order.OrderItem")
def sync_incoming_on_purchase_order_item_save(sender, instance, **kwargs):
    reservation_service.sync_incoming_for_po_items([instance])


@receiver(post_save, sender="purchase_order.Order")
def release_incoming_on_purchase_order_cancel(sender, instance, created, **kwargs):
    if created:
        return
    old_status = getattr(instance, "_old_status", None)
    if instance.status == old_status:
        return
    if str(instance.status) in reservation_service.PO_CANCELED_STATUSES:
        reservation_service.release_incoming_for_po(instance)
    elif str(old_status or "") in reservation_service.PO_CANCELED_STATUSES:
        # Re-opened PO: re-establish incoming rows.
        reservation_service.sync_incoming_for_po_items(list(instance.items.all()))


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


# --------------------------------------------------------------------------- #
# Shopify inventory push
# --------------------------------------------------------------------------- #
#
# Several InventoryLocation rows (e.g. Warehouse 1 and Warehouse 2) may share one
# ShopifyLocation. The service re-sums every affected (product, shopify_location)
# pair after commit, so these receivers only report which pairs were touched.
# Bulk paths (`InventoryLocationManager.bulk_*`) schedule their own single push
# and set `_skip_shopify_push` so the per-row delete signal stays quiet.


@receiver(post_save, sender=InventoryLocation)
def push_shopify_inventory_on_inventory_location_save(sender, instance, **kwargs):
    if getattr(instance, "_skip_shopify_push", False):
        return
    pairs = instance.shopify_push_pairs()
    instance._old_shopify_location_id = instance.shopify_location_id
    if pairs:
        ShopifyInventoryService.schedule_push(pairs)


@receiver(post_delete, sender=InventoryLocation)
def push_shopify_inventory_on_inventory_location_delete(sender, instance, **kwargs):
    if getattr(instance, "_skip_shopify_push", False):
        return
    if not instance.product_id or not instance.shopify_location_id:
        return
    ShopifyInventoryService.schedule_push(
        {(instance.product_id, instance.shopify_location_id)}
    )
