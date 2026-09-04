from django.db.models import Q
from django.utils import timezone

from inventory.integration.shopify.queries import get_inventory_by_sku
from inventory.models import FinishedProduct, InventoryLocation, Location
from inventory.schemas import (
    InventoryLocationShopifyIntegrationSchema,
    ProductShopifyIntegrationSchema,
)


class ShopifyInventoryService:
    @staticmethod
    def sync_shopify_inventory_to_finished_products(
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
                        shopify_location = InventoryLocationShopifyIntegrationSchema(
                            id=inventory_level.location.id,
                            last_sync_at=timezone.now(),
                            location_name=inventory_level.location.name,
                        )
                        inventory_location = InventoryLocation.objects.filter(
                            shopify_integration__id=inventory_level.location.id,
                            product=finished_product,
                        ).first()
                        if inventory_location:
                            inventory_location.shopify_integration = shopify_location
                            inventory_location.quantity = inventory_level.on_hand
                            inventory_location.quantity_reserved = (
                                inventory_level.committed
                            )
                            to_update_inventory_locations.append(inventory_location)
                        else:
                            inventory_location = InventoryLocation(
                                product=finished_product,
                                location=default_location,
                                quantity=inventory_level.on_hand,
                                quantity_reserved=inventory_level.committed,
                                shopify_integration=shopify_location,
                            )
                            to_create_inventory_locations.append(inventory_location)

        FinishedProduct.objects.bulk_update(
            to_update_finished_products, ["shopify_integration"]
        )

        if update_inventory:
            keep_ids = [
                inventory_location.id
                for inventory_location in to_update_inventory_locations
            ]
            InventoryLocation.objects.filter(
                product_id__in=finished_products.values("id")
            ).exclude(id__in=keep_ids).delete()
            if to_update_inventory_locations:
                InventoryLocation.objects.bulk_update(
                    to_update_inventory_locations,
                    ["shopify_integration", "quantity", "quantity_reserved"],
                )
            if to_create_inventory_locations:
                InventoryLocation.objects.bulk_create(to_create_inventory_locations)
