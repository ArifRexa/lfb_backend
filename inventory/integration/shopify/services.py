from django.db.models import Q
from django.utils import timezone

from inventory.integration.shopify.queries import get_inventory_by_sku
from inventory.models import FinishedProduct
from inventory.schemas import ShopifyIntegrationSchema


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
        to_update = []
        for item in data.items:
            finished_product: FinishedProduct | None = next(
                filter(lambda x: x.sku == item.sku, finished_products), None
            )
            if finished_product:
                finished_product.shopify_integration = ShopifyIntegrationSchema(
                    id=item.variant.id,
                    inventory_item_id=item.id,
                    last_sync_at=timezone.now(),
                )
                to_update.append(finished_product)
        FinishedProduct.objects.bulk_update(to_update, ["shopify_integration"])

        if update_inventory:
            pass
