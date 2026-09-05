"""Tests for restock suggestion location-level reservation sync and release."""

import uuid
from decimal import Decimal
from unittest.mock import patch

import pandas as pd
from django.test import TestCase
from django.utils import timezone

from client.constants import RestockSuggestionStatusChoices
from client.models import OrderItem, RestockSuggestion
from client.schemas import RestockSuggestionItem, RestockSuggestionItemList
from client.services.hattie_b import (
    DEFICIT_DF_COLUMNS,
    create_restock_suggestions_from_pmix_data,
    get_deficit_quantity_df_for_client,
)
from client.services.restock_suggestion import (
    create_co_order_from_restock_suggestion,
    release_restock_item_reservations,
    sync_restock_item_reservations,
)
from inventory.constants import (
    ReservationKindChoices,
    ReservationStatusChoices,
    VariantTypeChoices,
)
from inventory.models import (
    FinishedProduct,
    InventoryLocation,
    InventoryReservation,
    Location,
)
from inventory.services.reservation import set_reserved_quantity
from user.constants import UserRoleChoices
from user.models import User


def _uid():
    return uuid.uuid4().hex[:8]


def _ensure_staff_user(email, username, name):
    if User.objects.filter(email=email).exists():
        return
    User.objects.create_user(
        email=email,
        username=username,
        name=name,
        password="testpass",
        role=UserRoleChoices.OTHER,
    )


def _ensure_jacqueline():
    _ensure_staff_user("jacqueline@wearelfb.com", "jacqueline", "Jacqueline")


def _ensure_katie():
    # create_co_order_from_restock_suggestion assigns the restock task to Katie.
    _ensure_staff_user("katie@wearelfb.com", "katie", "Katie")


def _make_client_user(name="RestockClient"):
    uid = _uid()
    return User.objects.create_user(
        email=f"{name.lower()}{uid}@example.com",
        username=f"{name.lower()}{uid}",
        name=name,
        password="testpass",
        role=UserRoleChoices.CLIENT,
    )


def _make_product(client, *, stock=20, name=None):
    product = FinishedProduct.objects.create(
        name=name or f"Product {_uid()}",
        client=client,
        is_active=True,
        variant_type=VariantTypeChoices.FINISHED,
        # CO creation reads unit_price/unit_cost from the product (or its parent).
        unit_price=Decimal("10"),
        unit_cost=Decimal("4"),
    )
    InventoryLocation.objects.create(
        product=product,
        location=Location.get_default_location(),
        quantity=stock,
    )
    return product


def _item(product, *, reserved=5, suggested=5, accepted=None, is_active=True):
    if accepted is None:
        accepted = suggested
    return {
        "product_id": product.pk,
        "product_name": product.name,
        "quantity_sold": suggested,
        "quantity_suggested": suggested,
        "quantity_accepted": accepted,
        "quantity_reserved": reserved,
        "toast_product_identifier": product.name,
        "is_active": is_active,
    }


def _make_suggestion(client, items, status=RestockSuggestionStatusChoices.PENDING):
    return RestockSuggestion.objects.create(
        client=client,
        status=status,
        date=timezone.localdate(),
        items=items,
    )


def _hold(suggestion, product, quantity):
    """Create location-level holds for a suggestion (mirrors pmix creation)."""
    return set_reserved_quantity(
        product.pk,
        quantity,
        client_id=suggestion.client_id,
        restock_suggestion=suggestion,
    )


def _reserved_qty(items, index=0):
    row = items[index]
    if isinstance(row, dict):
        return row.get("quantity_reserved")
    return getattr(row, "quantity_reserved", None)


def _active_rows(**filters):
    return InventoryReservation.objects.filter(
        status=ReservationStatusChoices.ACTIVE, **filters
    )


def _location_reserved(product):
    return sum(
        InventoryLocation.objects.filter(product=product).values_list(
            "quantity_reserved", flat=True
        )
    )


class SyncReleaseHelpersTests(TestCase):
    def setUp(self):
        _ensure_jacqueline()
        self.client_user = _make_client_user()
        self.product = _make_product(self.client_user, stock=20)
        self.suggestion = _make_suggestion(
            self.client_user,
            [_item(self.product, reserved=10, suggested=10, accepted=10)],
        )
        _hold(self.suggestion, self.product, 10)

    def test_sync_shrinks_hold_and_rewrites_quantity_reserved(self):
        new_items = [_item(self.product, reserved=10, suggested=10, accepted=6)]

        result = sync_restock_item_reservations(self.suggestion, new_items)

        self.product.refresh_from_db()
        self.assertEqual(self.product.reserved_quantity, 6)
        self.assertEqual(_location_reserved(self.product), 6)
        self.assertEqual(result[0]["quantity_reserved"], 6)
        self.assertEqual(
            _active_rows(restock_suggestion=self.suggestion).count(), 1
        )

    def test_sync_grows_hold_when_accepted_rises(self):
        new_items = [_item(self.product, reserved=10, suggested=10, accepted=13)]

        result = sync_restock_item_reservations(self.suggestion, new_items)

        self.product.refresh_from_db()
        self.assertEqual(self.product.reserved_quantity, 13)
        self.assertEqual(result[0]["quantity_reserved"], 13)

    def test_sync_caps_at_available_stock(self):
        new_items = [_item(self.product, reserved=10, suggested=50, accepted=50)]

        result = sync_restock_item_reservations(self.suggestion, new_items)

        self.product.refresh_from_db()
        self.assertEqual(self.product.reserved_quantity, 20)
        self.assertEqual(result[0]["quantity_reserved"], 20)

    def test_release_zeros_items_and_location_counters(self):
        result = release_restock_item_reservations(self.suggestion)

        self.product.refresh_from_db()
        self.assertEqual(self.product.reserved_quantity, 0)
        self.assertEqual(_location_reserved(self.product), 0)
        self.assertEqual(result[0]["quantity_reserved"], 0)
        rows = InventoryReservation.objects.filter(restock_suggestion=self.suggestion)
        self.assertEqual(rows.count(), 1)
        self.assertEqual(rows.first().status, ReservationStatusChoices.RELEASED)
        self.assertIsNotNone(rows.first().released_at)

    def test_second_release_is_noop(self):
        release_restock_item_reservations(self.suggestion)
        release_restock_item_reservations(self.suggestion)

        self.product.refresh_from_db()
        self.assertEqual(self.product.reserved_quantity, 0)
        self.assertEqual(
            InventoryReservation.objects.filter(
                restock_suggestion=self.suggestion
            ).count(),
            1,
        )

    def test_sync_releases_when_item_deactivated(self):
        new_items = [
            _item(self.product, reserved=10, suggested=10, accepted=10, is_active=False)
        ]

        result = sync_restock_item_reservations(self.suggestion, new_items)

        self.product.refresh_from_db()
        self.assertEqual(self.product.reserved_quantity, 0)
        self.assertEqual(result[0]["quantity_reserved"], 0)
        self.assertFalse(_active_rows(restock_suggestion=self.suggestion).exists())

    def test_sync_holds_when_item_reactivated(self):
        release_restock_item_reservations(self.suggestion)
        new_items = [
            _item(self.product, reserved=0, suggested=10, accepted=7, is_active=True)
        ]

        result = sync_restock_item_reservations(self.suggestion, new_items)

        self.product.refresh_from_db()
        self.assertEqual(self.product.reserved_quantity, 7)
        self.assertEqual(result[0]["quantity_reserved"], 7)

    def test_sync_releases_products_dropped_from_items(self):
        other = _make_product(self.client_user, stock=5)
        new_items = [_item(other, reserved=0, suggested=3, accepted=3)]

        sync_restock_item_reservations(self.suggestion, new_items)

        self.product.refresh_from_db()
        other.refresh_from_db()
        self.assertEqual(self.product.reserved_quantity, 0)
        self.assertEqual(other.reserved_quantity, 3)


class RestockSuggestionSerializerReservationTests(TestCase):
    def setUp(self):
        from client.serializers.restock_suggestion import RestockSuggestionSerializer

        self.RestockSuggestionSerializer = RestockSuggestionSerializer
        _ensure_jacqueline()
        self.client_user = _make_client_user()
        self.product = _make_product(self.client_user, stock=20)
        self.suggestion = _make_suggestion(
            self.client_user,
            [_item(self.product, reserved=8, suggested=8, accepted=8)],
        )
        _hold(self.suggestion, self.product, 8)

    def test_update_items_while_pending_syncs_reserved(self):
        serializer = self.RestockSuggestionSerializer(
            self.suggestion,
            data={
                "items": [
                    _item(self.product, reserved=8, suggested=8, accepted=3),
                ]
            },
            partial=True,
        )
        self.assertTrue(serializer.is_valid(), serializer.errors)
        serializer.save()

        self.product.refresh_from_db()
        self.suggestion.refresh_from_db()
        self.assertEqual(self.product.reserved_quantity, 3)
        self.assertEqual(_location_reserved(self.product), 3)
        self.assertEqual(_reserved_qty(self.suggestion.items), 3)

    def test_update_status_rejected_releases_reserved(self):
        serializer = self.RestockSuggestionSerializer(
            self.suggestion,
            data={"status": RestockSuggestionStatusChoices.REJECTED},
            partial=True,
        )
        self.assertTrue(serializer.is_valid(), serializer.errors)
        serializer.save()

        self.product.refresh_from_db()
        self.suggestion.refresh_from_db()
        self.assertEqual(self.product.reserved_quantity, 0)
        self.assertEqual(_location_reserved(self.product), 0)
        self.assertEqual(
            self.suggestion.status, RestockSuggestionStatusChoices.REJECTED
        )
        self.assertEqual(_reserved_qty(self.suggestion.items), 0)


class RestockSuggestionModelReservationTests(TestCase):
    def setUp(self):
        _ensure_jacqueline()
        _ensure_katie()
        self.client_user = _make_client_user()
        self.product = _make_product(self.client_user, stock=20)
        self.suggestion = _make_suggestion(
            self.client_user,
            [_item(self.product, reserved=5, suggested=5, accepted=5)],
        )
        _hold(self.suggestion, self.product, 5)

    def test_reject_releases_reserved(self):
        self.suggestion.status = RestockSuggestionStatusChoices.REJECTED
        self.suggestion.save(update_fields=["status"])

        self.product.refresh_from_db()
        self.suggestion.refresh_from_db()
        self.assertEqual(self.product.reserved_quantity, 0)
        self.assertEqual(_reserved_qty(self.suggestion.items), 0)

    @patch(
        "client.services.restock_suggestion.create_co_order_from_restock_suggestion",
        return_value=None,
    )
    def test_approve_without_order_releases_reserved(self, _mock_create_order):
        self.suggestion.status = RestockSuggestionStatusChoices.APPROVED
        self.suggestion.save()

        self.product.refresh_from_db()
        self.suggestion.refresh_from_db()
        self.assertEqual(self.product.reserved_quantity, 0)
        self.assertEqual(_reserved_qty(self.suggestion.items), 0)

    @patch("client.services.restock_suggestion.create_packing_slip_file")
    def test_approve_transfers_hold_to_customer_order_items(self, mock_packing_slip):
        from django.core.files.base import ContentFile

        mock_packing_slip.return_value = ContentFile(b"pdf", name="slip.pdf")

        self.suggestion.status = RestockSuggestionStatusChoices.APPROVED
        self.suggestion.save()

        self.suggestion.refresh_from_db()
        self.product.refresh_from_db()
        self.assertIsNotNone(self.suggestion.customer_order)
        co_item = OrderItem.objects.get(order=self.suggestion.customer_order)

        # Hold stays on the product, now owned by the CO item.
        self.assertEqual(self.product.reserved_quantity, 5)
        self.assertEqual(_location_reserved(self.product), 5)
        self.assertFalse(_active_rows(restock_suggestion=self.suggestion).exists())
        co_rows = _active_rows(customer_order_item=co_item)
        self.assertEqual(co_rows.count(), 1)
        self.assertEqual(co_rows.first().quantity, 5)
        self.assertEqual(co_rows.first().kind, ReservationKindChoices.RESERVED)
        self.assertEqual(_reserved_qty(self.suggestion.items), 0)

    def test_delete_releases_reserved(self):
        self.suggestion.delete()

        self.product.refresh_from_db()
        self.assertEqual(self.product.reserved_quantity, 0)
        self.assertEqual(_location_reserved(self.product), 0)
        self.assertFalse(InventoryReservation.objects.exists())


class CreateCoOrderFromRestockSuggestionTests(TestCase):
    def setUp(self):
        _ensure_jacqueline()
        _ensure_katie()
        self.client_user = _make_client_user()
        self.active_product = _make_product(self.client_user, name="Active Product")
        self.inactive_product = _make_product(self.client_user, name="Inactive Product")
        self.suggestion = _make_suggestion(
            self.client_user,
            [
                _item(
                    self.active_product,
                    reserved=0,
                    suggested=5,
                    accepted=5,
                    is_active=True,
                ),
                _item(
                    self.inactive_product,
                    reserved=0,
                    suggested=5,
                    accepted=5,
                    is_active=False,
                ),
            ],
        )

    @patch("client.services.restock_suggestion.create_packing_slip_file")
    def test_skips_inactive_items_with_quantity_accepted(self, mock_packing_slip):
        from django.core.files.base import ContentFile

        mock_packing_slip.return_value = ContentFile(b"pdf", name="slip.pdf")

        order = create_co_order_from_restock_suggestion(self.suggestion)

        self.assertIsNotNone(order)
        items = OrderItem.objects.filter(order=order)
        self.assertEqual(items.count(), 1)
        self.assertEqual(items.first().product_id, self.active_product.pk)
        self.assertEqual(items.first().quantity, 5)


class CreateRestockSuggestionReservationTests(TestCase):
    def setUp(self):
        _ensure_jacqueline()
        self.client_user = _make_client_user()
        self.product = _make_product(self.client_user, stock=20)

    def _items(self, *, quantity=4, is_active=True):
        return {
            self.client_user.pk: RestockSuggestionItemList(
                [
                    RestockSuggestionItem(
                        toast_product_identifier=self.product.name,
                        product_id=self.product.pk,
                        product_name=self.product.name,
                        quantity_sold=quantity,
                        quantity_suggested=quantity,
                        quantity_accepted=quantity,
                        quantity_reserved=quantity,
                        is_active=is_active,
                    )
                ]
            )
        }

    @patch(
        "client.services.hattie_b.load_compound_restock_suggestions_with_product_information"
    )
    def test_create_reserves_at_location_level(self, mock_load):
        mock_load.return_value = self._items(quantity=4)

        created = create_restock_suggestions_from_pmix_data(pd.DataFrame())

        self.assertEqual(len(created), 1)
        self.product.refresh_from_db()
        self.assertEqual(self.product.reserved_quantity, 4)
        self.assertEqual(_location_reserved(self.product), 4)
        self.assertEqual(_reserved_qty(created[0].items), 4)
        row = _active_rows(restock_suggestion=created[0]).get()
        self.assertEqual(row.quantity, 4)
        self.assertEqual(row.product_id, self.product.pk)

    @patch(
        "client.services.hattie_b.load_compound_restock_suggestions_with_product_information"
    )
    def test_create_caps_reservation_at_available_stock(self, mock_load):
        mock_load.return_value = self._items(quantity=30)

        created = create_restock_suggestions_from_pmix_data(pd.DataFrame())

        created[0].refresh_from_db()
        self.product.refresh_from_db()
        self.assertEqual(self.product.reserved_quantity, 20)
        self.assertEqual(_reserved_qty(created[0].items), 20)

    @patch(
        "client.services.hattie_b.load_compound_restock_suggestions_with_product_information"
    )
    def test_create_skips_reservation_for_inactive_items(self, mock_load):
        mock_load.return_value = self._items(quantity=4, is_active=False)

        created = create_restock_suggestions_from_pmix_data(pd.DataFrame())

        self.assertEqual(len(created), 1)
        self.product.refresh_from_db()
        self.assertEqual(self.product.reserved_quantity, 0)
        self.assertEqual(_reserved_qty(created[0].items), 0)
        self.assertFalse(InventoryReservation.objects.exists())


class GetDeficitQuantityDfForClientTests(TestCase):
    def setUp(self):
        _ensure_jacqueline()
        self.client_user = _make_client_user()

    def test_returns_empty_dataframe_with_expected_columns_when_no_suggestions(self):
        deficit_df = get_deficit_quantity_df_for_client(self.client_user.pk)

        self.assertTrue(deficit_df.empty)
        self.assertEqual(list(deficit_df.columns), DEFICIT_DF_COLUMNS)

    def test_get_deficit_quantity_for_item_returns_zero_on_empty_dataframe(self):
        from client.services.hattie_b import get_deficit_quantity_for_item

        deficit_df = get_deficit_quantity_df_for_client(self.client_user.pk)

        self.assertEqual(
            get_deficit_quantity_for_item(
                deficit_df, self.client_user.pk, "some-product"
            ),
            0,
        )
