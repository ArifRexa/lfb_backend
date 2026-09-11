import logging
from collections import defaultdict
from collections.abc import Iterable

from celery.app import task
from django.db.models import Q
from django.utils import timezone

from inventory.integration.shopify import set_inventory_quantities
from inventory.integration.shopify.queries import get_inventory_by_sku
from inventory.models import FinishedProduct, InventoryLocation, Location
from inventory.schemas import (
    InventoryLocationShopifyIntegrationSchema,
    ProductShopifyIntegrationSchema,
)

logger = logging.getLogger(__name__)


def _integration_value(integration, key):
    if integration is None:
        return None
    if isinstance(integration, dict):
        return integration.get(key)
    return getattr(integration, key, None)


class ShopifyInventoryService:
    @staticmethod
    def pull_shopify_inventory_to_finished_products(
        shopify_store_code: str,
        update_inventory: bool = False,
    ):
        """
        Sync shopify inventory information to the finished products

        :param shopify_store_code: The Shopify store code from a client user
        :param update_inventory: Whether to update the inventory information. Override the inventory information in the finished product.
        """
        finished_products = FinishedProduct.objects.filter(
            Q(company__users__shopify_store_code=shopify_store_code)
            | Q(client__shopify_store_code=shopify_store_code)
        ).exclude(sku="")

        sku_list = list(finished_products.values_list("sku", flat=True))
        data = get_inventory_by_sku(shopify_store_code, sku_list)
        default_location = Location.get_default_location()
        to_update_finished_products = []
        to_update_inventory_locations = []
        to_create_inventory_locations = []
        for item in data.items:
            finished_product: FinishedProduct | None = next(
                filter(lambda x: x.sku == item.sku, finished_products), None
            )
            if finished_product:
                finished_product.shopify_integration = ProductShopifyIntegrationSchema(
                    id=item.variant.id,
                    inventory_item_id=item.id,
                    last_sync_at=timezone.now(),
                )
                to_update_finished_products.append(finished_product)

                if update_inventory:
                    for inventory_level in item.inventory_levels:
                        # Shopify `committed` is informational only. Our own
                        # holds live in InventoryReservation rows and drive
                        # `quantity_reserved`; never overwrite that column here.
                        shopify_location = InventoryLocationShopifyIntegrationSchema(
                            id=inventory_level.location.id,
                            last_sync_at=timezone.now(),
                            location_name=inventory_level.location.name,
                            committed=inventory_level.committed,
                        )
                        inventory_location = InventoryLocation.objects.filter(
                            shopify_integration__id=inventory_level.location.id,
                            product=finished_product,
                        ).first()
                        if inventory_location:
                            inventory_location.shopify_integration = shopify_location
                            inventory_location.quantity = inventory_level.on_hand
                            to_update_inventory_locations.append(inventory_location)
                        else:
                            inventory_location = InventoryLocation(
                                product=finished_product,
                                location=default_location,
                                quantity=inventory_level.on_hand,
                                shopify_integration=shopify_location,
                            )
                            to_create_inventory_locations.append(inventory_location)

        FinishedProduct.objects.bulk_update(
            to_update_finished_products, ["shopify_integration"]
        )

        if update_inventory:
            from inventory.services.reservation import recompute_product_reserved

            keep_ids = [
                inventory_location.id
                for inventory_location in to_update_inventory_locations
            ]
            # Locations holding active reservations (restock / CO holds or PO
            # incoming) are kept even when Shopify no longer reports them, so
            # the holds are not silently cascaded away.
            stale_locations = (
                InventoryLocation.objects.filter(
                    product_id__in=finished_products.values("id")
                )
                .exclude(id__in=keep_ids)
                .exclude(reservations__status="active")
            )
            deleted_product_ids = set(
                stale_locations.values_list("product_id", flat=True)
            )
            stale_locations.delete()
            if to_update_inventory_locations:
                InventoryLocation.objects.bulk_update(
                    to_update_inventory_locations,
                    ["shopify_integration", "quantity"],
                )
            if to_create_inventory_locations:
                InventoryLocation.objects.bulk_create(to_create_inventory_locations)
            if deleted_product_ids:
                recompute_product_reserved(deleted_product_ids)

    @staticmethod
    def push_shopify_inventory_from_scout(
        inventory_locations: Iterable[InventoryLocation],
        shopify_store_code: str,
    ) -> dict | None:
        grouped: dict[tuple, int] = defaultdict(int)
        for inventory_location in inventory_locations:
            shopify_integration_location_data = (
                InventoryLocationShopifyIntegrationSchema.model_validate(
                    inventory_location.shopify_integration
                )
            )
            shopify_integration_product_data = (
                ProductShopifyIntegrationSchema.model_validate(
                    inventory_location.product.shopify_integration
                )
            )
            if (
                not shopify_integration_location_data.is_valid
                or not shopify_integration_product_data.is_valid
            ):
                logger.warning(
                    "Skipping inventory location %s; missing Shopify inventory_item_id or location id",
                    getattr(inventory_location, "pk", None),
                )
                continue

            inventory_item_id = shopify_integration_product_data.inventory_item_id
            location_id = shopify_integration_location_data.id
            grouped[(inventory_item_id, location_id)] += int(
                inventory_location.quantity or 0
            )

        quantities = [
            {
                "inventoryItemId": inventory_item_id,
                "locationId": location_id,
                "quantity": quantity,
            }
            for (inventory_item_id, location_id), quantity in grouped.items()
        ]
        if not quantities:
            return None
        return set_inventory_quantities(shopify_store_code, quantities)
