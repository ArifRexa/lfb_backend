"""Tests for pushing aggregated InventoryLocation totals to Shopify.

Several InventoryLocation rows (e.g. Warehouse 1 and Warehouse 2) may map to
one ShopifyLocation; Shopify must receive the sum of those rows.
"""

import uuid
from unittest.mock import patch

from django.db import connection
from django.test import TestCase
from django.utils import timezone

from client.models import Company
from inventory.constants import MovementTypeChoices, VariantTypeChoices
from inventory.integration.shopify.services import _PendingShopifyPush
from inventory.models import (
    FinishedProduct,
    InventoryLocation,
    Location,
    ShopifyLocation,
    StockMovement,
)

PUSH_TARGET = "inventory.integration.shopify.services.set_inventory_quantities"


def _uid():
    return uuid.uuid4().hex[:8]


def _company(store_code=None):
    return Company.objects.create(
        name=f"Co {_uid()}",
        shopify_store_code=f"store-{_uid()}" if store_code is None else store_code,
    )


def _shopify_location(company, name="Shop"):
    return ShopifyLocation.objects.create(
        company=company,
        shopify_location_id=f"gid://shopify/Location/{_uid()}",
        name=name,
        last_sync_at=timezone.now(),
    )


def _product(company=None, inventory_item_id="gid://shopify/InventoryItem/1"):
    integration = None
    if inventory_item_id:
        integration = {
            "id": f"gid://shopify/ProductVariant/{_uid()}",
            "inventory_item_id": inventory_item_id,
        }
    return FinishedProduct.objects.create(
        name=f"Product {_uid()}",
        company=company,
        sku=f"SKU-{_uid()}",
        is_active=True,
        variant_type=VariantTypeChoices.FINISHED,
        shopify_integration=integration,
    )


def _location(name=None):
    return Location.objects.create(name=name or f"Warehouse {_uid()}")


def _stock(product, location, quantity, shopify_location=None):
    return InventoryLocation.objects.create(
        product=product,
        location=location,
        quantity=quantity,
        shopify_location=shopify_location,
    )


def _entries(mock):
    """Flatten every set_inventory_quantities call into (store, item, location, qty)."""
    result = []
    for call in mock.call_args_list:
        store_code, quantities = call.args[0], call.args[1]
        for entry in quantities:
            result.append(
                (
                    store_code,
                    entry["inventoryItemId"],
                    entry["locationId"],
                    entry["quantity"],
                )
            )
    return result


class ShopifyAggregatePushTests(TestCase):
    def setUp(self):
        self.company = _company()
        self.store = self.company.shopify_store_code
        self.shopify_a = _shopify_location(self.company, "Shopify A")
        self.shopify_b = _shopify_location(self.company, "Shopify B")
        self.product = _product(company=self.company)
        self.item_id = self.product.shopify_integration["inventory_item_id"]
        self.wh1 = _location("Warehouse 1")
        self.wh2 = _location("Warehouse 2")

    @staticmethod
    def _discard_fixture_pushes():
        """Drop pushes scheduled by fixture rows created earlier in the test.

        The whole test runs in one transaction, so pushes scheduled inside
        ``fn`` would otherwise merge into a fixture callback that
        ``captureOnCommitCallbacks`` never executes.
        """
        connection.run_on_commit = [
            entry
            for entry in connection.run_on_commit
            if not isinstance(entry[1], _PendingShopifyPush)
        ]

    def _run(self, fn, **patch_kwargs):
        self._discard_fixture_pushes()
        with patch(PUSH_TARGET, **patch_kwargs) as mock:
            with self.captureOnCommitCallbacks(execute=True):
                fn()
        return mock

    # ----------------------------------------------------------------- save

    def test_save_pushes_sum_of_all_rows_on_same_shopify_location(self):
        _stock(self.product, self.wh1, 5, self.shopify_a)
        mock = self._run(lambda: _stock(self.product, self.wh2, 7, self.shopify_a))

        self.assertEqual(
            _entries(mock),
            [(self.store, self.item_id, self.shopify_a.shopify_location_id, 12)],
        )

    def test_quantity_update_pushes_new_sum(self):
        row = _stock(self.product, self.wh1, 5, self.shopify_a)
        _stock(self.product, self.wh2, 7, self.shopify_a)

        def update():
            row.quantity = 10
            row.save()

        mock = self._run(update)
        self.assertEqual(
            _entries(mock),
            [(self.store, self.item_id, self.shopify_a.shopify_location_id, 17)],
        )

    def test_moving_row_to_other_shopify_location_pushes_both(self):
        row = _stock(self.product, self.wh1, 5, self.shopify_a)
        _stock(self.product, self.wh2, 7, self.shopify_a)
        row = InventoryLocation.objects.get(pk=row.pk)

        def move():
            row.shopify_location = self.shopify_b
            row.save()

        mock = self._run(move)
        self.assertCountEqual(
            _entries(mock),
            [
                (self.store, self.item_id, self.shopify_a.shopify_location_id, 7),
                (self.store, self.item_id, self.shopify_b.shopify_location_id, 5),
            ],
        )

    def test_second_save_on_same_instance_does_not_repush_old_location(self):
        row = _stock(self.product, self.wh1, 5, self.shopify_a)
        row = InventoryLocation.objects.get(pk=row.pk)

        def move():
            row.shopify_location = self.shopify_b
            row.save()

        self._run(move)

        def bump():
            row.quantity = 6
            row.save()

        mock = self._run(bump)
        self.assertEqual(
            _entries(mock),
            [(self.store, self.item_id, self.shopify_b.shopify_location_id, 6)],
        )

    # --------------------------------------------------------------- delete

    def test_delete_pushes_remaining_sum(self):
        row = _stock(self.product, self.wh1, 5, self.shopify_a)
        _stock(self.product, self.wh2, 7, self.shopify_a)

        mock = self._run(row.delete)
        self.assertEqual(
            _entries(mock),
            [(self.store, self.item_id, self.shopify_a.shopify_location_id, 7)],
        )

    def test_deleting_last_row_pushes_zero(self):
        row = _stock(self.product, self.wh1, 5, self.shopify_a)

        mock = self._run(row.delete)
        self.assertEqual(
            _entries(mock),
            [(self.store, self.item_id, self.shopify_a.shopify_location_id, 0)],
        )

    # ------------------------------------------------------------ bulk path

    def _movement(self, delta, **save_kwargs):
        before = self.product.quantity
        StockMovement(
            product=self.product,
            movement_type=MovementTypeChoices.ADJUSTMENT,
            quantity_before=before,
            quantity_delta=delta,
            quantity_after=before + delta,
            location_changes=[
                InventoryLocation(
                    product=self.product, location=self.wh1, quantity_delta=delta
                ),
                InventoryLocation(
                    product=self.product, location=self.wh2, quantity_delta=0
                ),
            ],
        ).save(**save_kwargs)

    def test_stock_movement_bulk_update_pushes_once_with_sum(self):
        _stock(self.product, self.wh1, 5, self.shopify_a)
        _stock(self.product, self.wh2, 7, self.shopify_a)

        mock = self._run(lambda: self._movement(3))
        self.assertEqual(mock.call_count, 1)
        self.assertEqual(
            _entries(mock),
            [(self.store, self.item_id, self.shopify_a.shopify_location_id, 15)],
        )

    def test_stock_movement_with_update_shopify_locations_false_does_not_push(self):
        _stock(self.product, self.wh1, 5, self.shopify_a)
        _stock(self.product, self.wh2, 7, self.shopify_a)

        mock = self._run(lambda: self._movement(3, update_shopify_locations=False))
        mock.assert_not_called()

    def test_stock_movement_dropping_rows_pushes_remaining_sum(self):
        _stock(self.product, self.wh1, 5, self.shopify_a)
        _stock(self.product, self.wh2, 7, self.shopify_a)

        def drop_wh2():
            StockMovement(
                product=self.product,
                movement_type=MovementTypeChoices.ADJUSTMENT,
                quantity_before=12,
                quantity_delta=-7,
                quantity_after=5,
                location_changes=[
                    InventoryLocation(
                        product=self.product, location=self.wh1, quantity_delta=0
                    ),
                ],
            ).save()

        mock = self._run(drop_wh2)
        self.assertEqual(mock.call_count, 1)
        self.assertEqual(
            _entries(mock),
            [(self.store, self.item_id, self.shopify_a.shopify_location_id, 5)],
        )

    def test_bulk_delete_with_update_shopify_false_does_not_push(self):
        rows = [
            _stock(self.product, self.wh1, 5, self.shopify_a),
            _stock(self.product, self.wh2, 7, self.shopify_a),
        ]
        mock = self._run(
            lambda: InventoryLocation.objects.bulk_delete(rows, update_shopify=False)
        )
        mock.assert_not_called()
        self.assertFalse(
            InventoryLocation.objects.filter(product=self.product).exists()
        )

    # ------------------------------------------------------------- skipping

    def test_row_without_shopify_location_is_ignored(self):
        mock = self._run(lambda: _stock(self.product, self.wh1, 5))
        mock.assert_not_called()

    def test_product_without_inventory_item_id_is_skipped(self):
        product = _product(company=self.company, inventory_item_id="")
        mock = self._run(lambda: _stock(product, self.wh1, 5, self.shopify_a))
        mock.assert_not_called()

    def test_company_without_store_code_is_skipped(self):
        company = _company(store_code="")
        shopify_location = _shopify_location(company)
        mock = self._run(lambda: _stock(self.product, self.wh1, 5, shopify_location))
        mock.assert_not_called()

    def test_push_failure_is_logged_not_raised(self):
        with self.assertLogs("inventory.integration.shopify.services", level="ERROR"):
            mock = self._run(
                lambda: _stock(self.product, self.wh1, 5, self.shopify_a),
                side_effect=RuntimeError("boom"),
            )
        mock.assert_called_once()

    def test_pushes_in_one_transaction_are_merged(self):
        _stock(self.product, self.wh1, 5, self.shopify_a)

        def two_writes():
            _stock(self.product, self.wh2, 7, self.shopify_a)
            _stock(self.product, _location(), 1, self.shopify_b)

        mock = self._run(two_writes)
        self.assertEqual(mock.call_count, 1)
        self.assertCountEqual(
            _entries(mock),
            [
                (self.store, self.item_id, self.shopify_a.shopify_location_id, 12),
                (self.store, self.item_id, self.shopify_b.shopify_location_id, 1),
            ],
        )
