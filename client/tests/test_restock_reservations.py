"""Tests for restock suggestion reserved_quantity sync and release."""

import uuid
from unittest.mock import patch

import pandas as pd
from django.test import TestCase
from django.utils import timezone

from client.constants import RestockSuggestionStatusChoices
from client.models import RestockSuggestion
from client.schemas import RestockSuggestionItem, RestockSuggestionItemList
from client.services.hattie_b import (
    DEFICIT_DF_COLUMNS,
    create_restock_suggestions_from_pmix_data,
    get_deficit_quantity_df_for_client,
)
from client.models import OrderItem
from client.services.restock_suggestion import (
    create_co_order_from_restock_suggestion,
    release_restock_item_reservations,
    sync_restock_item_reservations,
)
from inventory.constants import VariantTypeChoices
from inventory.models import FinishedProduct
from user.constants import UserRoleChoices
from user.models import User


def _uid():
    return uuid.uuid4().hex[:8]


def _ensure_jacqueline():
    if User.objects.filter(email="jacqueline@wearelfb.com").exists():
        return
    User.objects.create_user(
        email="jacqueline@wearelfb.com",
        username="jacqueline",
        name="Jacqueline",
        password="testpass",
        role=UserRoleChoices.OTHER,
    )


def _make_client_user(name="RestockClient"):
    uid = _uid()
    return User.objects.create_user(
        email=f"{name.lower()}{uid}@example.com",
        username=f"{name.lower()}{uid}",
        name=name,
        password="testpass",
        role=UserRoleChoices.CLIENT,
    )


def _make_product(client, *, reserved_quantity=0, name=None):
    return FinishedProduct.objects.create(
        name=name or f"Product {_uid()}",
        client=client,
        reserved_quantity=reserved_quantity,
        is_active=True,
        variant_type=VariantTypeChoices.FINISHED,
    )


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


def _reserved_qty(items, index=0):
    row = items[index]
    if isinstance(row, dict):
        return row.get("quantity_reserved")
    return getattr(row, "quantity_reserved", None)


class SyncReleaseHelpersTests(TestCase):
    def setUp(self):
        _ensure_jacqueline()
        self.client_user = _make_client_user()
        self.product = _make_product(self.client_user, reserved_quantity=10)

    def test_sync_adjusts_product_by_delta_and_rewrites_quantity_reserved(self):
        old_items = [_item(self.product, reserved=10, suggested=10, accepted=10)]
        new_items = [_item(self.product, reserved=10, suggested=10, accepted=6)]

        result = sync_restock_item_reservations(old_items, new_items)

        self.product.refresh_from_db()
        self.assertEqual(self.product.reserved_quantity, 6)
        self.assertEqual(result[0]["quantity_reserved"], 6)

    def test_sync_increases_reserved_when_accepted_rises(self):
        old_items = [_item(self.product, reserved=4, suggested=4, accepted=4)]
        new_items = [_item(self.product, reserved=4, suggested=4, accepted=7)]

        sync_restock_item_reservations(old_items, new_items)

        self.product.refresh_from_db()
        self.assertEqual(self.product.reserved_quantity, 13)

    def test_release_zeros_items_and_decrements_product(self):
        items = [_item(self.product, reserved=10, suggested=10)]

        result = release_restock_item_reservations(items)

        self.product.refresh_from_db()
        self.assertEqual(self.product.reserved_quantity, 0)
        self.assertEqual(result[0]["quantity_reserved"], 0)

    def test_second_release_is_noop(self):
        items = [_item(self.product, reserved=10, suggested=10)]
        once = release_restock_item_reservations(items)
        release_restock_item_reservations(once)

        self.product.refresh_from_db()
        self.assertEqual(self.product.reserved_quantity, 0)

    def test_sync_releases_when_item_deactivated(self):
        old_items = [
            _item(self.product, reserved=10, suggested=10, accepted=10, is_active=True)
        ]
        new_items = [
            _item(self.product, reserved=10, suggested=10, accepted=10, is_active=False)
        ]

        result = sync_restock_item_reservations(old_items, new_items)

        self.product.refresh_from_db()
        self.assertEqual(self.product.reserved_quantity, 0)
        self.assertEqual(result[0]["quantity_reserved"], 0)

    def test_sync_holds_when_item_reactivated(self):
        old_items = [
            _item(self.product, reserved=0, suggested=10, accepted=10, is_active=False)
        ]
        new_items = [
            _item(self.product, reserved=0, suggested=10, accepted=7, is_active=True)
        ]

        result = sync_restock_item_reservations(old_items, new_items)

        self.product.refresh_from_db()
        self.assertEqual(self.product.reserved_quantity, 17)
        self.assertEqual(result[0]["quantity_reserved"], 7)


class RestockSuggestionSerializerReservationTests(TestCase):
    def setUp(self):
        from client.serializers.restock_suggestion import RestockSuggestionSerializer

        self.RestockSuggestionSerializer = RestockSuggestionSerializer
        _ensure_jacqueline()
        self.client_user = _make_client_user()
        self.product = _make_product(self.client_user, reserved_quantity=8)
        self.suggestion = _make_suggestion(
            self.client_user,
            [_item(self.product, reserved=8, suggested=8, accepted=8)],
        )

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
        self.assertEqual(
            self.suggestion.status, RestockSuggestionStatusChoices.REJECTED
        )
        self.assertEqual(_reserved_qty(self.suggestion.items), 0)


class RestockSuggestionModelReservationTests(TestCase):
    def setUp(self):
        _ensure_jacqueline()
        self.client_user = _make_client_user()
        self.product = _make_product(self.client_user, reserved_quantity=5)
        self.suggestion = _make_suggestion(
            self.client_user,
            [_item(self.product, reserved=5, suggested=5, accepted=5)],
        )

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
    def test_approve_releases_reserved(self, _mock_create_order):
        self.suggestion.status = RestockSuggestionStatusChoices.APPROVED
        self.suggestion.save()

        self.product.refresh_from_db()
        self.suggestion.refresh_from_db()
        self.assertEqual(self.product.reserved_quantity, 0)
        self.assertEqual(_reserved_qty(self.suggestion.items), 0)

    def test_delete_releases_reserved(self):
        self.suggestion.delete()

        self.product.refresh_from_db()
        self.assertEqual(self.product.reserved_quantity, 0)


class CreateCoOrderFromRestockSuggestionTests(TestCase):
    def setUp(self):
        _ensure_jacqueline()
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
        self.product = _make_product(self.client_user, reserved_quantity=0)

    @patch(
        "client.services.hattie_b.load_compound_restock_suggestions_with_product_information"
    )
    def test_create_increments_product_reserved_quantity(self, mock_load):
        mock_load.return_value = {
            self.client_user.pk: RestockSuggestionItemList(
                [
                    RestockSuggestionItem(
                        toast_product_identifier=self.product.name,
                        product_id=self.product.pk,
                        product_name=self.product.name,
                        quantity_sold=4,
                        quantity_suggested=4,
                        quantity_accepted=4,
                        quantity_reserved=4,
                        is_active=True,
                    )
                ]
            )
        }

        created = create_restock_suggestions_from_pmix_data(pd.DataFrame())

        self.assertEqual(len(created), 1)
        self.product.refresh_from_db()
        self.assertEqual(self.product.reserved_quantity, 4)
        self.assertEqual(_reserved_qty(created[0].items), 4)

    @patch(
        "client.services.hattie_b.load_compound_restock_suggestions_with_product_information"
    )
    def test_create_skips_reservation_for_inactive_items(self, mock_load):
        mock_load.return_value = {
            self.client_user.pk: RestockSuggestionItemList(
                [
                    RestockSuggestionItem(
                        toast_product_identifier=self.product.name,
                        product_id=self.product.pk,
                        product_name=self.product.name,
                        quantity_sold=4,
                        quantity_suggested=4,
                        quantity_accepted=4,
                        quantity_reserved=4,
                        is_active=False,
                    )
                ]
            )
        }

        created = create_restock_suggestions_from_pmix_data(pd.DataFrame())

        self.assertEqual(len(created), 1)
        self.product.refresh_from_db()
        self.assertEqual(self.product.reserved_quantity, 0)
        self.assertEqual(_reserved_qty(created[0].items), 0)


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
