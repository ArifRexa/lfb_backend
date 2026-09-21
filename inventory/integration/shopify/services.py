import logging
from collections import defaultdict
from collections.abc import Iterable

from django.db import transaction
from django.db.models import Q, Sum
from django.utils import timezone

from client.models import Company
from inventory.integration.shopify import (
    normalize_store_code,
    set_inventory_quantities,
)
from inventory.integration.shopify.queries import (
    get_inventory_by_sku,
    list_shopify_locations,
)
from inventory.integration.shopify.schemas import ShopifyInventoryLocationData
from inventory.models import (
    FinishedProduct,
    InventoryLocation,
    Location,
    Product,
    ShopifyLocation,
)
from inventory.schemas import (
    InventoryLocationShopifyIntegrationSchema,
    ProductShopifyIntegrationSchema,
)
from user.models import ClientUser

logger = logging.getLogger(__name__)


class ShopifyInventoryService:
    @staticmethod
    def _company_for_store_code(shopify_store_code: str) -> Company:
        company = Company.objects.filter(
            shopify_store_code__iexact=shopify_store_code
        ).first()
        if company is not None:
            return company
        client_user = (
            ClientUser.objects.filter(shopify_store_code__iexact=shopify_store_code)
            .exclude(company__isnull=True)
            .select_related("company")
            .first()
        )
        if client_user is not None and client_user.company is not None:
            return client_user.company
        raise ValueError(
            f"Company not found for Shopify store code: {shopify_store_code}"
        )

    @staticmethod
    def pull_shopify_locations(
        shopify_store_code: str, update_locations: bool = True
    ) -> ShopifyInventoryLocationData:
        data = list_shopify_locations(shopify_store_code)
        if not update_locations:
            return data

        company = ShopifyInventoryService._company_for_store_code(shopify_store_code)
        now = timezone.now()
        shopify_ids = [location.id for location in data.locations]
        existing = {
            location.shopify_location_id: location
            for location in ShopifyLocation.objects.filter(
                shopify_location_id__in=shopify_ids
            )
        }
        to_create: list[ShopifyLocation] = []
        to_update: list[ShopifyLocation] = []
        for location in data.locations:
            if obj := existing.get(location.id):
                obj.name = location.name
                obj.is_active = location.is_active
                obj.last_sync_at = now
                to_update.append(obj)
            else:
                to_create.append(
                    ShopifyLocation(
                        company=company,
                        shopify_location_id=location.id,
                        name=location.name,
                        is_active=location.is_active,
                        last_sync_at=now,
                    )
                )

        with transaction.atomic():
            if to_create:
                ShopifyLocation.objects.bulk_create(to_create)
            if to_update:
                ShopifyLocation.objects.bulk_update(
                    to_update, ["name", "is_active", "last_sync_at"]
                )
        return data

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
            # Pulled from Shopify: never echo these writes back to Shopify.
            InventoryLocation.objects.bulk_delete(
                list(stale_locations), update_shopify=False
            )
            if to_update_inventory_locations:
                InventoryLocation.objects.bulk_update(
                    to_update_inventory_locations,
                    ["shopify_integration", "quantity"],
                    update_shopify=False,
                )
            if to_create_inventory_locations:
                InventoryLocation.objects.bulk_create(
                    to_create_inventory_locations, update_shopify=False
                )
            if deleted_product_ids:
                recompute_product_reserved(deleted_product_ids)

    @staticmethod
    def push_shopify_inventory_for_pairs(
        pairs: Iterable[tuple[int | None, int | None]],
    ) -> None:
        """Hard-set Shopify quantities for ``(product_id, shopify_location_id)`` pairs.

        Several ``InventoryLocation`` rows (e.g. Warehouse 1 and Warehouse 2) can
        map to the same ``ShopifyLocation``; the quantity pushed for a pair is the
        sum of ``quantity`` over all rows of that product at that Shopify location.
        Pairs with no remaining rows are pushed as ``0``.
        """
        clean_pairs = {
            (int(product_id), int(shopify_location_id))
            for product_id, shopify_location_id in pairs or ()
            if product_id is not None and shopify_location_id is not None
        }
        if not clean_pairs:
            return

        product_ids = {product_id for product_id, _ in clean_pairs}
        shopify_location_ids = {location_id for _, location_id in clean_pairs}

        shopify_locations = {
            location.pk: location
            for location in ShopifyLocation.objects.filter(
                pk__in=shopify_location_ids
            ).select_related("company")
        }
        inventory_item_ids: dict[int, int | str] = {}
        for product in Product.objects.filter(pk__in=product_ids):
            integration = ProductShopifyIntegrationSchema.model_validate(
                product.shopify_integration or {}
            )
            if integration.is_valid:
                inventory_item_ids[product.pk] = integration.inventory_item_id
            else:
                logger.warning(
                    "Skipping Shopify push for product %s; missing inventory_item_id",
                    product.pk,
                )

        totals: dict[tuple[int, int], int] = defaultdict(int)
        rows = (
            InventoryLocation.objects.filter(
                product_id__in=product_ids,
                shopify_location_id__in=shopify_location_ids,
            )
            .values("product_id", "shopify_location_id")
            .annotate(total=Sum("quantity"))
        )
        for row in rows:
            totals[(row["product_id"], row["shopify_location_id"])] = int(
                row["total"] or 0
            )

        by_store: dict[str, list[dict]] = defaultdict(list)
        for product_id, shopify_location_id in sorted(clean_pairs):
            inventory_item_id = inventory_item_ids.get(product_id)
            if inventory_item_id is None:
                continue
            shopify_location = shopify_locations.get(shopify_location_id)
            if shopify_location is None:
                logger.warning(
                    "Skipping Shopify push; ShopifyLocation %s not found",
                    shopify_location_id,
                )
                continue
            store_code = normalize_store_code(
                shopify_location.company.shopify_store_code or ""
            )
            if not store_code:
                logger.warning(
                    "Skipping Shopify push for ShopifyLocation %s; company %s has no store code",
                    shopify_location_id,
                    shopify_location.company_id,
                )
                continue
            by_store[store_code].append(
                {
                    "inventoryItemId": inventory_item_id,
                    "locationId": shopify_location.shopify_location_id,
                    "quantity": totals.get((product_id, shopify_location_id), 0),
                }
            )

        for store_code, quantities in by_store.items():
            try:
                set_inventory_quantities(store_code, quantities)
            except Exception:
                logger.exception(
                    "Failed to push Shopify inventory for store %s: %s",
                    store_code,
                    quantities,
                )

    @staticmethod
    def schedule_push(pairs: Iterable[tuple[int | None, int | None]]) -> None:
        """Push the given pairs after the current transaction commits.

        Pushes scheduled inside the same transaction are merged into a single
        callback, so e.g. location writes that update one row and delete
        another result in one Shopify call per store.
        """
        frozen = {
            (product_id, shopify_location_id)
            for product_id, shopify_location_id in pairs or ()
            if product_id is not None and shopify_location_id is not None
        }
        if not frozen:
            return

        connection = transaction.get_connection()
        if connection.in_atomic_block:
            # ``run_on_commit`` holds ``(savepoint_ids, func, robust)`` entries and
            # is discarded on rollback, so merging into a pending callback there
            # cannot leak pairs into a later transaction.
            for entry in getattr(connection, "run_on_commit", ()):
                func = entry[1]
                if isinstance(func, _PendingShopifyPush):
                    func.pairs |= frozen
                    return
        transaction.on_commit(_PendingShopifyPush(frozen))


class _PendingShopifyPush:
    """on_commit callable accumulating pairs scheduled within one transaction."""

    def __init__(self, pairs: set[tuple[int, int]]):
        self.pairs = set(pairs)

    def __call__(self) -> None:
        ShopifyInventoryService.push_shopify_inventory_for_pairs(self.pairs)
