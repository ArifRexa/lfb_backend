"""Tests for location-level inventory reservations (inventory.services.reservation)."""

import uuid
from datetime import date
from unittest.mock import patch

from django.db.models import Sum
from django.test import TestCase
from rest_framework import status
from rest_framework.test import APITestCase

from client.constants import OrderStatusChoices as COStatus
from client.constants import RestockSuggestionStatusChoices
from client.models import Order as COrder
from client.models import OrderItem as COItem
from client.models import RestockSuggestion, RestockSuggestionItem
from inventory.constants import (
    ReservationKindChoices,
    ReservationStatusChoices,
    VariantTypeChoices,
)
from inventory.integration.shopify.schemas import (
    ShopifyInventoryBySkuData,
    ShopifyInventoryItem,
    ShopifyInventoryLevel,
    ShopifyLocationRef,
    ShopifyQuantity,
    ShopifyVariantRef,
)
from inventory.models import (
    FinishedProduct,
    InventoryLocation,
    InventoryReservation,
    Location,
)
from inventory.services import reservation as svc
from purchase_order.constants import OrderStatusChoices as POStatus
from purchase_order.models import Order as POrder
from purchase_order.models import OrderItem as POItem
from purchase_order.models import Vendor
from user.constants import UserRoleChoices
from user.models import User


def _uid():
    return uuid.uuid4().hex[:8]


def _client(shopify_store_code=""):
    uid = _uid()
    return User.objects.create_user(
        email=f"client{uid}@example.com",
        username=f"client{uid}",
        name=f"Client {uid}",
        password="testpass",
        role=UserRoleChoices.CLIENT,
        shopify_store_code=shopify_store_code,
    )


def _product(client=None, sku=""):
    return FinishedProduct.objects.create(
        name=f"Product {_uid()}",
        client=client,
        sku=sku,
        is_active=True,
        variant_type=VariantTypeChoices.FINISHED,
    )


def _location(name, ordering=0):
    return Location.objects.create(name=name, ordering=ordering)


def _stock(product, location, quantity, client=None, shopify_id=None):
    kwargs = {}
    if shopify_id:
        kwargs["shopify_integration"] = {"id": shopify_id, "location_name": location.name}
    return InventoryLocation.objects.create(
        product=product, location=location, quantity=quantity, client=client, **kwargs
    )


def _suggestion(client):
    # RestockSuggestion post_save notifies Jacqueline; make sure she exists.
    if not User.objects.filter(email="jacqueline@wearelfb.com").exists():
        User.objects.create_user(
            email="jacqueline@wearelfb.com",
            username="jacqueline",
            name="Jacqueline",
            password="testpass",
            role=UserRoleChoices.OTHER,
        )
    return RestockSuggestion.objects.create(
        client=client,
        status=RestockSuggestionStatusChoices.PENDING,
        date=date.today(),
    )


def _line(suggestion, product, *, accepted=0, ordering=0, **kwargs):
    return RestockSuggestionItem.objects.create(
        restock_suggestion=suggestion,
        product=product,
        product_name=product.name,
        quantity_suggested=accepted,
        quantity_accepted=accepted,
        ordering=ordering,
        **kwargs,
    )


def _active(**filters):
    return InventoryReservation.objects.filter(
        status=ReservationStatusChoices.ACTIVE, **filters
    )


def _reserved_at(inventory_location):
    inventory_location.refresh_from_db()
    return inventory_location.quantity_reserved


class SetReservedQuantityTests(TestCase):
    def setUp(self):
        self.client_user = _client()
        self.product = _product(self.client_user)
        self.loc_a = _location("A", ordering=1)
        self.loc_b = _location("B", ordering=2)
        self.inv_a = _stock(self.product, self.loc_a, 5)
        self.inv_b = _stock(self.product, self.loc_b, 10)
        self.suggestion = _suggestion(self.client_user)
        self.line = _line(self.suggestion, self.product, accepted=12)

    def test_allocates_across_locations_most_available_first(self):
        held = svc.set_reserved_quantity(
            self.product, 12, restock_suggestion_item=self.line
        )

        self.assertEqual(held, 12)
        rows = {
            r.inventory_location_id: r.quantity
            for r in _active(restock_suggestion_item=self.line)
        }
        self.assertEqual(rows, {self.inv_b.pk: 10, self.inv_a.pk: 2})
        self.assertEqual(_reserved_at(self.inv_b), 10)
        self.assertEqual(_reserved_at(self.inv_a), 2)
        self.inv_b.refresh_from_db()
        self.assertEqual(self.inv_b.quantity_available, 0)
        self.product.refresh_from_db()
        self.assertEqual(self.product.reserved_quantity, 12)

    def test_product_total_quantity_tracks_location_on_hand(self):
        self.product.refresh_from_db()
        self.assertEqual(self.product.total_quantity, 15)

        self.inv_a.quantity = 8
        self.inv_a.save()
        self.product.refresh_from_db()
        self.assertEqual(self.product.total_quantity, 18)

        svc.set_reserved_quantity(self.product, 12, restock_suggestion_item=self.line)
        self.product.refresh_from_db()
        self.assertEqual(self.product.total_quantity, 18)
        self.assertEqual(self.product.reserved_quantity, 12)

    def test_prefers_client_matching_location(self):
        other_client = _client()
        loc_c = _location("C", ordering=3)
        inv_c = _stock(self.product, loc_c, 3, client=self.client_user)
        _stock(self.product, _location("D"), 50, client=other_client)

        svc.set_reserved_quantity(
            self.product,
            2,
            client_id=self.client_user.pk,
            restock_suggestion_item=self.line,
        )

        row = _active(restock_suggestion_item=self.line).get()
        self.assertEqual(row.inventory_location_id, inv_c.pk)

    def test_shrink_reduces_most_recent_rows_and_deletes_empty_rows(self):
        svc.set_reserved_quantity(self.product, 12, restock_suggestion_item=self.line)

        held = svc.set_reserved_quantity(
            self.product, 3, restock_suggestion_item=self.line
        )

        self.assertEqual(held, 3)
        rows = list(_active(restock_suggestion_item=self.line))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].inventory_location_id, self.inv_b.pk)
        self.assertEqual(rows[0].quantity, 3)
        self.assertEqual(_reserved_at(self.inv_a), 0)
        self.assertEqual(_reserved_at(self.inv_b), 3)
        self.product.refresh_from_db()
        self.assertEqual(self.product.reserved_quantity, 3)

    def test_caps_at_available_and_reports_held_total(self):
        held = svc.set_reserved_quantity(
            self.product, 40, restock_suggestion_item=self.line
        )
        self.assertEqual(held, 15)

    def test_shortfall_raises_when_not_allowed(self):
        with self.assertRaises(ValueError):
            svc.set_reserved_quantity(
                self.product,
                40,
                allow_shortfall=False,
                restock_suggestion_item=self.line,
            )

    def test_two_sources_share_availability(self):
        other = _suggestion(self.client_user)
        other_line = _line(other, self.product, accepted=10)
        svc.set_reserved_quantity(self.product, 10, restock_suggestion_item=self.line)

        held = svc.set_reserved_quantity(self.product, 10, restock_suggestion_item=other_line)

        self.assertEqual(held, 5)
        self.product.refresh_from_db()
        self.assertEqual(self.product.reserved_quantity, 15)

    def test_release_and_fulfill_close_rows_and_zero_counters(self):
        svc.set_reserved_quantity(self.product, 12, restock_suggestion_item=self.line)

        released = svc.release(restock_suggestion_item=self.line, note="rejected")

        self.assertEqual(released, 2)
        self.assertFalse(_active(restock_suggestion_item=self.line).exists())
        rows = InventoryReservation.objects.filter(restock_suggestion_item=self.line)
        self.assertTrue(all(r.status == ReservationStatusChoices.RELEASED for r in rows))
        self.assertTrue(all(r.released_at is not None for r in rows))
        self.assertEqual(_reserved_at(self.inv_a), 0)
        self.assertEqual(_reserved_at(self.inv_b), 0)
        self.product.refresh_from_db()
        self.assertEqual(self.product.reserved_quantity, 0)

        # Once closed, rows stay closed and idempotent re-release is a no-op.
        self.assertEqual(svc.release(restock_suggestion_item=self.line), 0)

    def test_requires_exactly_one_source(self):
        with self.assertRaises(ValueError):
            svc.set_reserved_quantity(self.product, 1)
        with self.assertRaises(ValueError):
            svc.set_reserved_quantity(
                self.product,
                1,
                restock_suggestion_item=self.line,
                customer_order_item=1,
            )

    def test_deleting_source_cascades_and_recomputes_counters(self):
        svc.set_reserved_quantity(self.product, 12, restock_suggestion_item=self.line)

        InventoryReservation.objects.filter(restock_suggestion_item=self.line).delete()

        self.assertEqual(_reserved_at(self.inv_a), 0)
        self.assertEqual(_reserved_at(self.inv_b), 0)
        self.product.refresh_from_db()
        self.assertEqual(self.product.reserved_quantity, 0)


class TransferRestockToCoTests(TestCase):
    def setUp(self):
        self.client_user = _client()
        self.product = _product(self.client_user)
        self.other_product = _product(self.client_user)
        self.inv = _stock(self.product, _location("A"), 20)
        self.other_inv = _stock(self.other_product, _location("B"), 20)
        self.suggestion = _suggestion(self.client_user)
        self.line = _line(self.suggestion, self.product, accepted=5)
        self.other_line = _line(
            self.suggestion, self.other_product, accepted=4, ordering=1
        )
        svc.set_reserved_quantity(self.product, 5, restock_suggestion_item=self.line)
        svc.set_reserved_quantity(
            self.other_product, 4, restock_suggestion_item=self.other_line
        )
        self.order = COrder.objects.create(client=self.client_user)

    def test_transfers_matching_rows_releases_orphans_and_aligns_quantity(self):
        # bulk_create mirrors create_co_order_from_restock_suggestion (no signals)
        (item,) = COItem.objects.bulk_create(
            [COItem(order=self.order, product=self.product, quantity=7)]
        )

        svc.transfer_restock_to_co(self.suggestion, [item])

        self.assertFalse(
            _active(restock_suggestion_item__restock_suggestion=self.suggestion).exists()
        )
        co_row = _active(customer_order_item=item).get()
        self.assertEqual(co_row.quantity, 7)  # grown from 5 to the CO quantity
        self.assertIsNone(co_row.restock_suggestion_item_id)
        self.assertEqual(_reserved_at(self.inv), 7)
        # Product without a CO item is released.
        orphan = InventoryReservation.objects.get(product=self.other_product)
        self.assertEqual(orphan.status, ReservationStatusChoices.RELEASED)
        self.assertEqual(_reserved_at(self.other_inv), 0)


class CustomerOrderLifecycleTests(TestCase):
    def setUp(self):
        self.client_user = _client()
        self.product = _product(self.client_user)
        self.inv = _stock(self.product, _location("A"), 20)
        self.order = COrder.objects.create(client=self.client_user)

    def test_item_create_reserves_and_quantity_edit_resyncs(self):
        item = COItem.objects.create(order=self.order, product=self.product, quantity=6)

        self.assertEqual(_active(customer_order_item=item).get().quantity, 6)
        self.assertEqual(_reserved_at(self.inv), 6)

        item.quantity = 9
        item.save()
        self.assertEqual(_active(customer_order_item=item).get().quantity, 9)
        self.assertEqual(_reserved_at(self.inv), 9)

        item.delivered_quantity = 4
        item.save()
        self.assertEqual(_active(customer_order_item=item).get().quantity, 5)

    def test_cancelled_releases_and_reopen_reholds(self):
        item = COItem.objects.create(order=self.order, product=self.product, quantity=6)

        self.order.status = COStatus.CANCELLED
        self.order.save()

        row = InventoryReservation.objects.get(customer_order_item=item)
        self.assertEqual(row.status, ReservationStatusChoices.RELEASED)
        self.assertEqual(_reserved_at(self.inv), 0)

        order = COrder.objects.get(pk=self.order.pk)
        order.status = COStatus.CONFIRMED
        order.save()
        self.assertEqual(_active(customer_order_item=item).get().quantity, 6)
        self.assertEqual(_reserved_at(self.inv), 6)

    def test_delivered_fulfils(self):
        item = COItem.objects.create(order=self.order, product=self.product, quantity=6)

        self.order.status = COStatus.DELIVERED
        with patch("client.models.Order.on_set_status_delivered", create=True):
            self.order.save()

        row = InventoryReservation.objects.get(customer_order_item=item)
        self.assertEqual(row.status, ReservationStatusChoices.FULFILLED)
        self.assertEqual(_reserved_at(self.inv), 0)
        self.inv.refresh_from_db()
        self.assertEqual(self.inv.quantity, 20)  # no stock deduction

    def test_item_delete_cascades_and_recomputes(self):
        item = COItem.objects.create(order=self.order, product=self.product, quantity=6)
        self.assertEqual(_reserved_at(self.inv), 6)

        item.delete()

        self.assertFalse(InventoryReservation.objects.exists())
        self.assertEqual(_reserved_at(self.inv), 0)
        self.product.refresh_from_db()
        self.assertEqual(self.product.reserved_quantity, 0)

    def test_sync_co_item_reservations_for_bulk_created_items(self):
        items = COItem.objects.bulk_create(
            [COItem(order=self.order, product=self.product, quantity=3)]
        )
        self.assertFalse(InventoryReservation.objects.exists())

        svc.sync_co_item_reservations(self.order, items)

        self.assertEqual(_active(customer_order_item=items[0]).get().quantity, 3)

    def test_upsert_items_clears_stale_prefetch_when_removing_line(self):
        """OrderViewSet loads with_items(); delete must not sync deleted PKs."""
        from client.serializers.order import OrderSerializer

        product_b = _product(self.client_user)
        inv_b = _stock(product_b, _location("B"), 20)
        item_a = COItem.objects.create(
            order=self.order, product=self.product, quantity=6
        )
        item_b = COItem.objects.create(order=self.order, product=product_b, quantity=4)
        self.assertEqual(_active(customer_order_item=item_a).get().quantity, 6)
        self.assertEqual(_active(customer_order_item=item_b).get().quantity, 4)

        order = COrder.objects.with_items().get(pk=self.order.pk)
        OrderSerializer()._upsert_items(
            order,
            [{"id": item_a.pk, "product_id": self.product.pk, "quantity": 6}],
        )

        self.assertFalse(COItem.objects.filter(pk=item_b.pk).exists())
        self.assertEqual(_active(customer_order_item=item_a).get().quantity, 6)
        self.assertEqual(_reserved_at(self.inv), 6)
        self.assertEqual(_reserved_at(inv_b), 0)
        self.assertFalse(
            InventoryReservation.objects.filter(customer_order_item_id=item_b.pk).exists()
        )


class PurchaseOrderIncomingTests(TestCase):
    def setUp(self):
        self.client_user = _client()
        self.product = _product(self.client_user)
        self.inv = _stock(self.product, _location("A"), 2)
        self.vendor = Vendor.objects.create(name=f"Vendor {_uid()}")
        self.co = COrder.objects.create(client=self.client_user)
        self.co_item = COItem.objects.create(
            order=self.co, product=self.product, quantity=10
        )
        self.po = POrder.objects.create(
            vendor=self.vendor, order_date=date.today(), sale_order=self.co
        )

    def _incoming(self, item):
        return InventoryReservation.objects.filter(
            purchase_order_item=item, kind=ReservationKindChoices.INCOMING
        )

    def test_item_create_records_incoming_at_product_location(self):
        item = POItem.objects.create(
            order=self.po, product=self.product, quantity=10, client_order_item=self.co_item
        )

        row = self._incoming(item).get()
        self.assertEqual(row.status, ReservationStatusChoices.ACTIVE)
        self.assertEqual(row.quantity, 10)
        self.assertEqual(row.inventory_location_id, self.inv.pk)
        self.inv.refresh_from_db()
        self.assertEqual(self.inv.quantity_incoming, 10)
        # Incoming never counts as reserved / available.
        self.assertEqual(self.inv.quantity_reserved, 2)  # CO item hold on 2 in stock
        self.assertEqual(self.inv.quantity_available, 0)

    def test_partial_and_full_receipt(self):
        item = POItem.objects.create(
            order=self.po, product=self.product, quantity=10, client_order_item=self.co_item
        )

        item.received_quantity = 4
        item.save()
        self.assertEqual(self._incoming(item).get().quantity, 6)
        self.inv.refresh_from_db()
        self.assertEqual(self.inv.quantity_incoming, 6)

        item.received_quantity = 10
        item.save()
        row = self._incoming(item).get()
        self.assertEqual(row.status, ReservationStatusChoices.FULFILLED)
        self.assertEqual(row.quantity, 6)
        self.inv.refresh_from_db()
        self.assertEqual(self.inv.quantity_incoming, 0)

    def test_quantity_increase_grows_incoming(self):
        item = POItem.objects.create(
            order=self.po, product=self.product, quantity=10, client_order_item=self.co_item
        )
        item.quantity = 15
        item.save()
        self.assertEqual(self._incoming(item).get().quantity, 15)

    def test_po_cancel_releases_and_reopen_restores(self):
        item = POItem.objects.create(
            order=self.po, product=self.product, quantity=10, client_order_item=self.co_item
        )

        self.po.status = POStatus.CANCELED
        self.po.save()
        row = self._incoming(item).get()
        self.assertEqual(row.status, ReservationStatusChoices.RELEASED)
        self.inv.refresh_from_db()
        self.assertEqual(self.inv.quantity_incoming, 0)

        po = POrder.objects.get(pk=self.po.pk)
        po.status = POStatus.PLACED
        with patch("purchase_order.models.order.Order.on_status_placed", create=True):
            po.save()
        self.assertEqual(
            self._incoming(item).filter(status=ReservationStatusChoices.ACTIVE).get().quantity,
            10,
        )

    def test_creates_default_location_when_product_has_none(self):
        bare_product = _product(self.client_user)
        co_item = COItem.objects.create(order=self.co, product=bare_product, quantity=3)

        item = POItem.objects.create(
            order=self.po, product=bare_product, quantity=3, client_order_item=co_item
        )

        row = self._incoming(item).get()
        location = row.inventory_location
        self.assertEqual(location.location, Location.get_default_location())
        self.assertEqual(location.quantity, 0)
        self.assertEqual(location.client_id, self.client_user.pk)
        self.assertEqual(location.quantity_incoming, 3)

    def test_accept_incoming_full_adds_on_hand(self):
        item = POItem.objects.create(
            order=self.po, product=self.product, quantity=10, client_order_item=self.co_item
        )
        row = self._incoming(item).get()

        accepted = svc.accept_incoming(row)

        self.inv.refresh_from_db()
        item.refresh_from_db()
        self.po.refresh_from_db()
        self.assertEqual(self.inv.quantity, 12)
        self.assertEqual(item.received_quantity, 10)
        self.assertEqual(accepted.status, ReservationStatusChoices.FULFILLED)
        self.assertEqual(self.inv.quantity_incoming, 0)
        self.assertEqual(self.po.status, POStatus.PROCESSED)

    def test_accept_incoming_partial(self):
        item = POItem.objects.create(
            order=self.po, product=self.product, quantity=10, client_order_item=self.co_item
        )
        row = self._incoming(item).get()

        accepted = svc.accept_incoming(row, quantity=4)

        self.inv.refresh_from_db()
        item.refresh_from_db()
        self.assertEqual(self.inv.quantity, 6)
        self.assertEqual(item.received_quantity, 4)
        self.assertEqual(accepted.status, ReservationStatusChoices.ACTIVE)
        self.assertEqual(accepted.quantity, 6)
        self.assertEqual(self.inv.quantity_incoming, 6)
        self.po.refresh_from_db()
        self.assertNotEqual(self.po.status, POStatus.PROCESSED)

    def test_accept_incoming_quantity_too_large(self):
        item = POItem.objects.create(
            order=self.po, product=self.product, quantity=10, client_order_item=self.co_item
        )
        row = self._incoming(item).get()
        with self.assertRaises(ValueError):
            svc.accept_incoming(row, quantity=99)

    def test_reject_incoming_does_not_add_stock_or_revive(self):
        item = POItem.objects.create(
            order=self.po, product=self.product, quantity=10, client_order_item=self.co_item
        )
        row = self._incoming(item).get()

        rejected = svc.reject_incoming(row)

        self.inv.refresh_from_db()
        item.refresh_from_db()
        self.assertEqual(rejected.status, ReservationStatusChoices.REJECTED)
        self.assertEqual(self.inv.quantity, 2)
        self.assertEqual(item.received_quantity, 0)
        self.assertEqual(self.inv.quantity_incoming, 0)

        item.save()
        self.assertFalse(
            self._incoming(item).filter(status=ReservationStatusChoices.ACTIVE).exists()
        )
        self.assertEqual(
            self._incoming(item).get().status, ReservationStatusChoices.REJECTED
        )

    def test_quantity_increase_after_reject_creates_only_extra(self):
        item = POItem.objects.create(
            order=self.po, product=self.product, quantity=10, client_order_item=self.co_item
        )
        svc.reject_incoming(self._incoming(item).get())

        item.quantity = 15
        item.save()
        active = self._incoming(item).filter(status=ReservationStatusChoices.ACTIVE).get()
        self.assertEqual(active.quantity, 5)
        self.assertEqual(
            self._incoming(item).filter(status=ReservationStatusChoices.REJECTED).count(),
            1,
        )


class ShopifyPullTests(TestCase):
    def setUp(self):
        self.store = f"store-{_uid()}"
        self.client_user = _client(shopify_store_code=self.store)
        self.product = _product(self.client_user, sku=f"SKU-{_uid()}")
        self.shopify_loc = _stock(
            self.product, _location("Shopify"), 5, shopify_id="gid://shopify/Location/1"
        )
        self.held_loc = _stock(self.product, _location("Held"), 5)
        self.stale_loc = _stock(self.product, _location("Stale"), 5)
        self.suggestion = _suggestion(self.client_user)
        self.line = _line(self.suggestion, self.product, accepted=8)
        # Hold 3 on the Shopify location and 5 on the "Held" location.
        svc.set_reserved_quantity(
            self.product, 8, restock_suggestion_item=self.line
        )

    def _payload(self, on_hand=12, committed=7):
        return ShopifyInventoryBySkuData(
            items=[
                ShopifyInventoryItem(
                    id="gid://shopify/InventoryItem/1",
                    sku=self.product.sku,
                    tracked=True,
                    variant=ShopifyVariantRef(id="gid://shopify/ProductVariant/1", title="v"),
                    inventory_levels=[
                        ShopifyInventoryLevel(
                            location=ShopifyLocationRef(
                                id="gid://shopify/Location/1", name="Shopify"
                            ),
                            quantities=[
                                ShopifyQuantity(name="on_hand", quantity=on_hand),
                                ShopifyQuantity(name="committed", quantity=committed),
                            ],
                        )
                    ],
                )
            ]
        )

    @patch("inventory.integration.shopify.services.get_inventory_by_sku")
    def test_pull_keeps_our_reserved_and_stores_committed(self, mock_get):
        from inventory.integration.shopify.services import ShopifyInventoryService

        mock_get.return_value = self._payload(on_hand=12, committed=7)
        before = _reserved_at(self.shopify_loc)
        self.assertGreater(before, 0)

        ShopifyInventoryService.pull_shopify_inventory_to_finished_products(
            self.store, update_inventory=True
        )

        self.shopify_loc.refresh_from_db()
        self.assertEqual(self.shopify_loc.quantity, 12)
        self.assertEqual(self.shopify_loc.quantity_reserved, before)
        self.assertEqual(self.shopify_loc.shopify_integration["committed"], 7)
        # Location with active holds survives; unreserved stale one is removed.
        self.assertTrue(InventoryLocation.objects.filter(pk=self.held_loc.pk).exists())
        self.assertFalse(InventoryLocation.objects.filter(pk=self.stale_loc.pk).exists())
        self.assertEqual(
            _active(restock_suggestion_item=self.line).aggregate(
                total=Sum("quantity")
            )["total"],
            8,
        )


class InventoryReservationViewSetTests(APITestCase):
    url = "/api/v1/inventory/reservations/"

    def setUp(self):
        self.staff = User.objects.create_user(
            email=f"staff{_uid()}@example.com",
            username=f"staff{_uid()}",
            name="Staff",
            password="testpass",
            role=UserRoleChoices.ADMIN,
        )
        self.client_user = _client()
        self.product = _product(self.client_user, sku=f"SKU-{_uid()}")
        self.warehouse = _location("Warehouse", ordering=1)
        self.inv = _stock(
            self.product, self.warehouse, 10, client=self.client_user
        )
        self.suggestion = _suggestion(self.client_user)
        self.line = _line(self.suggestion, self.product, accepted=4)
        svc.set_reserved_quantity(
            self.product,
            4,
            client_id=self.client_user.pk,
            restock_suggestion_item=self.line,
        )
        self.client.force_authenticate(user=self.staff)

    def test_list_active_by_product(self):
        response = self.client.get(
            self.url,
            {"status": ReservationStatusChoices.ACTIVE, "product": self.product.pk},
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        rows = response.data["results"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["product"]["id"], self.product.pk)
        self.assertEqual(rows[0]["source_type"], "restock_suggestion_item")
        self.assertEqual(rows[0]["quantity"], 4)

    def test_filter_client_and_source_type(self):
        restock = self.client.get(
            self.url,
            {
                "client": self.client_user.pk,
                "source_type": "restock_suggestion_item",
            },
        )
        self.assertEqual(restock.status_code, status.HTTP_200_OK)
        self.assertEqual(restock.data["count"], 1)

        co_only = self.client.get(
            self.url, {"source_type": "customer_order_item"}
        )
        self.assertEqual(co_only.status_code, status.HTTP_200_OK)
        self.assertEqual(co_only.data["count"], 0)

    def test_search_by_sku(self):
        response = self.client.get(self.url, {"search": self.product.sku})
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["count"], 1)

    def test_create_is_not_allowed(self):
        response = self.client.post(self.url, {}, format="json")
        self.assertEqual(response.status_code, status.HTTP_405_METHOD_NOT_ALLOWED)

    def test_accept_reserved_kind_is_rejected(self):
        row = _active(restock_suggestion_item=self.line).get()
        response = self.client.post(
            f"{self.url}{row.pk}/accept/", {}, format="json"
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_reject_reserved_kind_is_rejected(self):
        row = _active(restock_suggestion_item=self.line).get()
        response = self.client.post(
            f"{self.url}{row.pk}/reject/", {}, format="json"
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)


class IncomingReservationActionAPITests(APITestCase):
    url = "/api/v1/inventory/reservations/"

    def setUp(self):
        self.staff = User.objects.create_user(
            email=f"staff{_uid()}@example.com",
            username=f"staff{_uid()}",
            name="Staff",
            password="testpass",
            role=UserRoleChoices.ADMIN,
        )
        self.client_user = _client()
        self.product = _product(self.client_user, sku=f"SKU-{_uid()}")
        self.inv = _stock(self.product, _location("A"), 2, client=self.client_user)
        self.vendor = Vendor.objects.create(name=f"Vendor {_uid()}")
        self.co = COrder.objects.create(client=self.client_user)
        self.co_item = COItem.objects.create(
            order=self.co, product=self.product, quantity=10
        )
        self.po = POrder.objects.create(
            vendor=self.vendor, order_date=date.today(), sale_order=self.co
        )
        self.item = POItem.objects.create(
            order=self.po,
            product=self.product,
            quantity=10,
            client_order_item=self.co_item,
        )
        self.row = InventoryReservation.objects.get(
            purchase_order_item=self.item, kind=ReservationKindChoices.INCOMING
        )
        self.client.force_authenticate(user=self.staff)

    def test_accept_partial_adds_on_hand(self):
        response = self.client.post(
            f"{self.url}{self.row.pk}/accept/",
            {"quantity": 4},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["status"], ReservationStatusChoices.ACTIVE)
        self.assertEqual(response.data["quantity"], 6)

        self.inv.refresh_from_db()
        self.item.refresh_from_db()
        self.assertEqual(self.inv.quantity, 6)
        self.assertEqual(self.item.received_quantity, 4)
        self.assertEqual(self.inv.quantity_incoming, 6)

    def test_accept_full_fulfills(self):
        response = self.client.post(
            f"{self.url}{self.row.pk}/accept/", {}, format="json"
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["status"], ReservationStatusChoices.FULFILLED)

        self.inv.refresh_from_db()
        self.item.refresh_from_db()
        self.po.refresh_from_db()
        self.assertEqual(self.inv.quantity, 12)
        self.assertEqual(self.item.received_quantity, 10)
        self.assertEqual(self.inv.quantity_incoming, 0)
        self.assertEqual(self.po.status, POStatus.PROCESSED)

    def test_reject_deactivates(self):
        response = self.client.post(
            f"{self.url}{self.row.pk}/reject/", {}, format="json"
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["status"], ReservationStatusChoices.REJECTED)

        self.inv.refresh_from_db()
        self.item.refresh_from_db()
        self.assertEqual(self.inv.quantity, 2)
        self.assertEqual(self.item.received_quantity, 0)
        self.assertEqual(self.inv.quantity_incoming, 0)

        again = self.client.post(
            f"{self.url}{self.row.pk}/reject/", {}, format="json"
        )
        self.assertEqual(again.status_code, status.HTTP_400_BAD_REQUEST)


class InventoryLocationViewSetGeneratedFieldTests(APITestCase):
    """PATCH responses must reflect DB-computed ``quantity_available``."""

    def setUp(self):
        self.staff = User.objects.create_user(
            email=f"staff{_uid()}@example.com",
            username=f"staff{_uid()}",
            name="Staff",
            password="testpass",
            role=UserRoleChoices.ADMIN,
        )
        self.client_user = _client()
        self.product = _product(self.client_user, sku=f"SKU-{_uid()}")
        self.warehouse = _location("Warehouse", ordering=1)
        self.inv = _stock(self.product, self.warehouse, 556, client=self.client_user)
        self.suggestion = _suggestion(self.client_user)
        self.line = _line(self.suggestion, self.product, accepted=14)
        svc.set_reserved_quantity(
            self.product,
            14,
            client_id=self.client_user.pk,
            restock_suggestion_item=self.line,
        )
        self.client.force_authenticate(user=self.staff)

    def test_patch_quantity_returns_fresh_quantity_available(self):
        self.inv.refresh_from_db()
        self.assertEqual(self.inv.quantity_available, 556 - 14)

        response = self.client.patch(
            f"/api/v1/inventory/locations/{self.inv.pk}/",
            {"quantity": 44},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["quantity"], 44)
        self.assertEqual(response.data["quantity_reserved"], 14)
        self.assertEqual(response.data["quantity_available"], 44 - 14)
        self.assertEqual(
            response.data["quantity_available"],
            InventoryLocation.objects.get(pk=self.inv.pk).quantity_available,
        )
