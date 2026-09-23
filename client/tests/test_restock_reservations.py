"""Tests for restock suggestion location-level reservation sync and release."""

import uuid
from decimal import Decimal
from unittest.mock import patch

import pandas as pd
from django.test import TestCase
from django.utils import timezone
from rest_framework import status
from rest_framework.exceptions import ValidationError
from rest_framework.test import APITestCase

import project.serializers  # noqa: F401
from client.constants import RestockRejectReasonChoices, RestockSuggestionStatusChoices
from client.models import Order, OrderItem, RestockSuggestion, RestockSuggestionItem
from client.serializers.order import OrderSerializer
from client.services.hattie_b import (
    DEFICIT_DF_COLUMNS,
    create_restock_suggestions_from_pmix_data,
    get_deficit_quantity_df_for_client,
)
from client.services.restock_suggestion import (
    create_co_order_from_restock_suggestion,
    create_restock_order_task_from_co,
    format_restock_week_label,
    refresh_restock_suggestion_items,
    upsert_restock_items,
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
from inventory.services.reservation import (
    release_for_restock_suggestion,
    set_reserved_quantity,
    sync_restock_item_reservations,
)
from project.models import Task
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
    _ensure_staff_user("katie@wearelfb.com", "katie", "Katie")


def _ensure_will():
    _ensure_staff_user("will@wearelfb.com", "will", "Will")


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
        unit_price=Decimal("10"),
        unit_cost=Decimal("4"),
    )
    InventoryLocation.objects.create(
        product=product,
        location=Location.get_default_location(),
        quantity=stock,
    )
    return product


def _item_kwargs(product, *, suggested=5, accepted=None, is_active=True):
    if accepted is None:
        accepted = suggested
    return {
        "product": product,
        "product_name": product.name,
        "quantity_sold": suggested,
        "quantity_suggested": suggested,
        "quantity_accepted": accepted,
        "toast_product_identifier": product.name,
        "is_active": is_active,
    }


def _make_item(suggestion, product, *, suggested=5, accepted=None, is_active=True, ordering=0):
    return RestockSuggestionItem.objects.create(
        restock_suggestion=suggestion,
        ordering=ordering,
        **_item_kwargs(
            product, suggested=suggested, accepted=accepted, is_active=is_active
        ),
    )


def _make_suggestion(client, items=None, status=RestockSuggestionStatusChoices.PENDING):
    suggestion = RestockSuggestion.objects.create(
        client=client,
        status=status,
        date=timezone.localdate(),
    )
    for index, row in enumerate(items or []):
        RestockSuggestionItem.objects.create(
            restock_suggestion=suggestion,
            ordering=index,
            **row,
        )
    return suggestion


def _hold(item, quantity):
    return set_reserved_quantity(
        item.product_id,
        quantity,
        client_id=item.restock_suggestion.client_id,
        restock_suggestion_item=item,
    )


def _payload(item, **overrides):
    data = {
        "id": item.pk,
        "product_id": item.product_id,
        "product_name": item.product_name,
        "quantity_sold": item.quantity_sold,
        "quantity_suggested": item.quantity_suggested,
        "quantity_accepted": item.quantity_accepted,
        "toast_product_identifier": item.toast_product_identifier,
        "is_active": item.is_active,
    }
    data.update(overrides)
    return data


def _reserved_qty(suggestion, index=0):
    item = list(suggestion.items.order_by("ordering", "id"))[index]
    return item.quantity_reserved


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


def _set_stock(product, quantity):
    """Set on-hand without violating generated ``quantity_available`` (>= 0)."""
    from inventory.services.reservation import recompute_product_reserved

    location = product.inventory_locations.first()
    updates = {"quantity": quantity}
    if int(location.quantity_reserved or 0) > quantity:
        updates["quantity_reserved"] = quantity
    InventoryLocation.objects.filter(pk=location.pk).update(**updates)
    recompute_product_reserved([product.pk])


class SyncReleaseHelpersTests(TestCase):
    def setUp(self):
        _ensure_jacqueline()
        self.client_user = _make_client_user()
        self.product = _make_product(self.client_user, stock=20)
        self.suggestion = _make_suggestion(self.client_user)
        self.item = _make_item(self.suggestion, self.product, suggested=10, accepted=10)
        _hold(self.item, 10)

    def test_sync_shrinks_hold(self):
        self.item.quantity_accepted = 6
        self.item.save()
        result = sync_restock_item_reservations([self.item])

        self.product.refresh_from_db()
        self.assertEqual(self.product.reserved_quantity, 6)
        self.assertEqual(_location_reserved(self.product), 6)
        self.assertEqual(result[self.item.pk], 6)
        self.assertEqual(
            _active_rows(restock_suggestion_item=self.item).count(), 1
        )

    def test_sync_grows_hold_when_accepted_rises(self):
        self.item.quantity_accepted = 13
        self.item.save()
        result = sync_restock_item_reservations([self.item])

        self.product.refresh_from_db()
        self.assertEqual(self.product.reserved_quantity, 13)
        self.assertEqual(result[self.item.pk], 13)

    def test_sync_caps_at_available_stock(self):
        self.item.quantity_accepted = 50
        self.item.save()
        result = sync_restock_item_reservations([self.item])

        self.product.refresh_from_db()
        self.assertEqual(self.product.reserved_quantity, 20)
        self.assertEqual(result[self.item.pk], 20)

    def test_release_zeros_location_counters(self):
        released = release_for_restock_suggestion(self.suggestion)

        self.product.refresh_from_db()
        self.assertEqual(released, 1)
        self.assertEqual(self.product.reserved_quantity, 0)
        self.assertEqual(_location_reserved(self.product), 0)
        self.assertEqual(_reserved_qty(self.suggestion), 0)
        rows = InventoryReservation.objects.filter(restock_suggestion_item=self.item)
        self.assertEqual(rows.count(), 1)
        self.assertEqual(rows.first().status, ReservationStatusChoices.RELEASED)
        self.assertIsNotNone(rows.first().released_at)

    def test_second_release_is_noop(self):
        release_for_restock_suggestion(self.suggestion)
        release_for_restock_suggestion(self.suggestion)

        self.product.refresh_from_db()
        self.assertEqual(self.product.reserved_quantity, 0)
        self.assertEqual(
            InventoryReservation.objects.filter(
                restock_suggestion_item=self.item
            ).count(),
            1,
        )

    def test_sync_releases_when_item_deactivated(self):
        upsert_restock_items(
            self.suggestion, [_payload(self.item, is_active=False)]
        )

        self.product.refresh_from_db()
        self.assertEqual(self.product.reserved_quantity, 0)
        self.assertEqual(_reserved_qty(self.suggestion), 0)
        self.assertFalse(_active_rows(restock_suggestion_item=self.item).exists())

    def test_sync_holds_when_item_reactivated(self):
        release_for_restock_suggestion(self.suggestion)
        upsert_restock_items(
            self.suggestion,
            [_payload(self.item, is_active=True, quantity_accepted=7)],
        )

        self.product.refresh_from_db()
        self.assertEqual(self.product.reserved_quantity, 7)
        self.assertEqual(_reserved_qty(self.suggestion), 7)

    def test_upsert_releases_products_dropped_from_items(self):
        other = _make_product(self.client_user, stock=5)
        upsert_restock_items(
            self.suggestion,
            [
                {
                    "product_id": other.pk,
                    "product_name": other.name,
                    "quantity_suggested": 3,
                    "quantity_accepted": 3,
                    "is_active": True,
                }
            ],
        )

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
        self.suggestion = _make_suggestion(self.client_user)
        self.item = _make_item(self.suggestion, self.product, suggested=8, accepted=8)
        _hold(self.item, 8)

    def test_update_items_while_pending_syncs_reserved(self):
        serializer = self.RestockSuggestionSerializer(
            self.suggestion,
            data={"items": [_payload(self.item, quantity_accepted=3)]},
            partial=True,
        )
        self.assertTrue(serializer.is_valid(), serializer.errors)
        serializer.save()

        self.product.refresh_from_db()
        self.assertEqual(self.product.reserved_quantity, 3)
        self.assertEqual(_location_reserved(self.product), 3)
        self.assertEqual(_reserved_qty(self.suggestion), 3)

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
        self.assertEqual(_reserved_qty(self.suggestion), 0)


class RestockSuggestionModelReservationTests(TestCase):
    def setUp(self):
        _ensure_jacqueline()
        _ensure_katie()
        self.client_user = _make_client_user()
        self.product = _make_product(self.client_user, stock=20)
        self.suggestion = _make_suggestion(self.client_user)
        self.item = _make_item(self.suggestion, self.product, suggested=5, accepted=5)
        _hold(self.item, 5)

    def test_reject_releases_reserved(self):
        self.suggestion.status = RestockSuggestionStatusChoices.REJECTED
        self.suggestion.save(update_fields=["status"])

        self.product.refresh_from_db()
        self.assertEqual(self.product.reserved_quantity, 0)
        self.assertEqual(_reserved_qty(self.suggestion), 0)

    @patch(
        "client.services.restock_suggestion.create_co_order_from_restock_suggestion",
        return_value=None,
    )
    def test_approve_without_order_releases_reserved(self, _mock_create_order):
        self.suggestion.status = RestockSuggestionStatusChoices.APPROVED
        self.suggestion.save()

        self.product.refresh_from_db()
        self.assertEqual(self.product.reserved_quantity, 0)
        self.assertEqual(_reserved_qty(self.suggestion), 0)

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

        self.assertEqual(self.product.reserved_quantity, 5)
        self.assertEqual(_location_reserved(self.product), 5)
        self.assertFalse(
            _active_rows(restock_suggestion_item=self.item).exists()
        )
        co_rows = _active_rows(customer_order_item=co_item)
        self.assertEqual(co_rows.count(), 1)
        self.assertEqual(co_rows.first().quantity, 5)
        self.assertEqual(co_rows.first().kind, ReservationKindChoices.RESERVED)
        self.assertEqual(_reserved_qty(self.suggestion), 0)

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
        _ensure_will()
        self.client_user = _make_client_user()
        self.active_product = _make_product(self.client_user, name="Active Product")
        self.inactive_product = _make_product(self.client_user, name="Inactive Product")
        self.suggestion = _make_suggestion(
            self.client_user,
            [
                _item_kwargs(self.active_product, suggested=5, accepted=5, is_active=True),
                _item_kwargs(
                    self.inactive_product, suggested=5, accepted=5, is_active=False
                ),
            ],
        )

    def test_skips_inactive_items_with_quantity_accepted(self):
        order = create_co_order_from_restock_suggestion(self.suggestion)

        self.assertIsNotNone(order)
        items = OrderItem.objects.filter(order=order)
        self.assertEqual(items.count(), 1)
        self.assertEqual(items.first().product_id, self.active_product.pk)
        self.assertEqual(items.first().quantity, 5)
        self.assertIsNotNone(order.task_id)
        self.assertEqual(order.task.customer_order_id, order.pk)
        self.assertIn(self.active_product.name, order.task.description)
        self.assertIn(
            format_restock_week_label(self.suggestion.date),
            order.task.name,
        )
        subtask = order.task.subtasks.get()
        self.assertEqual(subtask.name, "Print Barcode Labels")
        self.assertEqual(subtask.description, order.task.description)
        self.assertEqual(subtask.assignee.email, "will@wearelfb.com")


class CreateRestockOrderTaskFromCoTests(TestCase):
    def setUp(self):
        _ensure_katie()
        _ensure_will()
        self.client_user = _make_client_user()
        self.product = _make_product(self.client_user, name="Catalog Product")
        self.order = Order.objects.create(
            client=self.client_user,
            order_date=timezone.localdate(),
            custom_items=[{"name": "Uncataloged Hat", "quantity": 2}],
        )
        OrderItem.objects.create(
            order=self.order,
            product=self.product,
            quantity=3,
        )

    def test_attaches_task_from_existing_order_items(self):
        task = create_restock_order_task_from_co(self.order)

        self.order.refresh_from_db()
        self.assertEqual(self.order.task_id, task.pk)
        self.assertEqual(task.customer_order_id, self.order.pk)
        self.assertIn(self.product.name, task.description)
        self.assertIn("Uncataloged Hat", task.description)
        self.assertIn(
            format_restock_week_label(self.order.order_date),
            task.name,
        )
        subtask = task.subtasks.get()
        self.assertEqual(subtask.name, "Print Barcode Labels")
        self.assertEqual(subtask.description, task.description)
        self.assertEqual(subtask.assignee.email, "will@wearelfb.com")

    def test_order_products_table_sorts_catalog_rows_by_size(self):
        large = _make_product(self.client_user, name="Alpha Shirt / L")
        small = _make_product(self.client_user, name="Alpha Shirt / S")
        OrderItem.objects.create(order=self.order, product=large, quantity=1)
        OrderItem.objects.create(order=self.order, product=small, quantity=1)

        task = create_restock_order_task_from_co(self.order)

        self.assertLess(
            task.description.index("Alpha Shirt / S"),
            task.description.index("Alpha Shirt / L"),
        )

    def test_updating_co_items_refreshes_order_products_table(self):
        task = create_restock_order_task_from_co(self.order)
        other = Task.objects.create(
            project=task.project,
            parent=task,
            name="Other notes",
            description="Keep me",
            customer_order=self.order,
        )
        item = self.order.items.get()

        serializer = OrderSerializer(
            instance=self.order,
            data={
                "items": [
                    {
                        "id": item.pk,
                        "product": self.product.pk,
                        "quantity": 9,
                    }
                ],
                "custom_items": [{"name": "New Custom", "quantity": 4}],
            },
            partial=True,
        )
        self.assertTrue(serializer.is_valid(), serializer.errors)
        serializer.save()

        task.refresh_from_db()
        subtask = task.subtasks.get(name="Print Barcode Labels")
        other.refresh_from_db()
        disclaimer = "Updating CO items updates this table."
        self.assertIn(">9<", task.description)
        self.assertIn("New Custom", task.description)
        self.assertNotIn("Uncataloged Hat", task.description)
        self.assertIn(disclaimer, task.description)
        self.assertEqual(subtask.description, task.description)
        self.assertEqual(other.description, "Keep me")

    def test_rejects_when_order_already_has_a_task(self):
        create_restock_order_task_from_co(self.order)

        with self.assertRaises(ValidationError) as caught:
            create_restock_order_task_from_co(self.order)
        self.assertEqual(str(caught.exception.detail[0]), "Order already has a task")


class CreateRestockSuggestionReservationTests(TestCase):
    def setUp(self):
        _ensure_jacqueline()
        self.client_user = _make_client_user()
        self.product = _make_product(self.client_user, stock=20)

    def _items(self, *, quantity=4, is_active=True):
        return {
            self.client_user.pk: [
                RestockSuggestionItem(
                    toast_product_identifier=self.product.name,
                    product_id=self.product.pk,
                    product_name=self.product.name,
                    quantity_sold=quantity,
                    quantity_suggested=quantity,
                    quantity_accepted=quantity,
                    is_active=is_active,
                )
            ]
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
        self.assertEqual(_reserved_qty(created[0]), 4)
        row = _active_rows(
            restock_suggestion_item__restock_suggestion=created[0]
        ).get()
        self.assertEqual(row.quantity, 4)
        self.assertEqual(row.product_id, self.product.pk)

    @patch(
        "client.services.hattie_b.load_compound_restock_suggestions_with_product_information"
    )
    def test_create_caps_reservation_at_available_stock(self, mock_load):
        mock_load.return_value = self._items(quantity=30)

        created = create_restock_suggestions_from_pmix_data(pd.DataFrame())

        self.product.refresh_from_db()
        self.assertEqual(self.product.reserved_quantity, 20)
        self.assertEqual(_reserved_qty(created[0]), 20)

    @patch(
        "client.services.hattie_b.load_compound_restock_suggestions_with_product_information"
    )
    def test_create_skips_reservation_for_inactive_items(self, mock_load):
        mock_load.return_value = self._items(quantity=4, is_active=False)

        created = create_restock_suggestions_from_pmix_data(pd.DataFrame())

        self.assertEqual(len(created), 1)
        self.product.refresh_from_db()
        self.assertEqual(self.product.reserved_quantity, 0)
        self.assertEqual(_reserved_qty(created[0]), 0)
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
                deficit_df, self.client_user.pk, 12345
            ),
            0,
        )


class RefreshRestockSuggestionItemsTests(TestCase):
    def setUp(self):
        _ensure_jacqueline()
        self.client_user = _make_client_user()
        self.product = _make_product(self.client_user, stock=20)
        self.suggestion = _make_suggestion(self.client_user)
        self.item = _make_item(
            self.suggestion, self.product, suggested=10, accepted=10
        )
        _hold(self.item, 10)

    def test_stock_drop_recaps_suggested_and_rereserves(self):
        _set_stock(self.product, 4)

        refresh_restock_suggestion_items(self.suggestion)

        self.item.refresh_from_db()
        self.product.refresh_from_db()
        self.assertEqual(self.item.quantity_suggested, 4)
        self.assertEqual(self.item.quantity_accepted, 4)
        self.assertEqual(self.item.quantity_reserved, 4)
        self.assertTrue(self.item.is_active)
        self.assertEqual(self.product.reserved_quantity, 4)
        self.assertEqual(_location_reserved(self.product), 4)

        rows = InventoryReservation.objects.filter(restock_suggestion_item=self.item)
        self.assertEqual(rows.count(), 2)
        self.assertEqual(
            rows.filter(status=ReservationStatusChoices.RELEASED).count(), 1
        )
        active = rows.get(status=ReservationStatusChoices.ACTIVE)
        self.assertEqual(active.quantity, 4)

    def test_stock_increase_grows_back_to_quantity_sold(self):
        _set_stock(self.product, 4)
        refresh_restock_suggestion_items(self.suggestion)
        self.item.refresh_from_db()
        self.assertEqual(self.item.quantity_suggested, 4)

        _set_stock(self.product, 20)
        refresh_restock_suggestion_items(self.suggestion)

        self.item.refresh_from_db()
        self.product.refresh_from_db()
        self.assertEqual(self.item.quantity_sold, 10)
        self.assertEqual(self.item.quantity_suggested, 10)
        self.assertEqual(self.item.quantity_accepted, 10)
        self.assertEqual(self.item.quantity_reserved, 10)
        self.assertEqual(self.product.reserved_quantity, 10)

    def test_non_pending_is_noop(self):
        RestockSuggestion.objects.filter(pk=self.suggestion.pk).update(
            status=RestockSuggestionStatusChoices.EMAIL_SENT
        )
        self.suggestion.refresh_from_db()

        refresh_restock_suggestion_items(self.suggestion)

        self.item.refresh_from_db()
        self.product.refresh_from_db()
        self.assertEqual(self.item.quantity_suggested, 10)
        self.assertEqual(self.item.quantity_accepted, 10)
        self.assertEqual(self.item.quantity_reserved, 10)
        self.assertEqual(self.product.reserved_quantity, 10)
        self.assertEqual(
            _active_rows(restock_suggestion_item=self.item).count(), 1
        )

    def test_out_of_stock_line_reactivates_when_stock_returns(self):
        _set_stock(self.product, 0)
        refresh_restock_suggestion_items(self.suggestion)
        self.item.refresh_from_db()
        self.assertFalse(self.item.is_active)
        self.assertEqual(
            self.item.reject_reason, RestockRejectReasonChoices.OUT_OF_STOCK
        )
        self.assertEqual(self.item.quantity_suggested, 0)
        self.assertEqual(self.item.quantity_reserved, 0)

        _set_stock(self.product, 10)
        self.suggestion.refresh_from_db()
        refresh_restock_suggestion_items(self.suggestion)

        self.item.refresh_from_db()
        self.product.refresh_from_db()
        self.assertTrue(self.item.is_active)
        self.assertEqual(self.item.reject_reason, "")
        self.assertEqual(self.item.quantity_suggested, 10)
        self.assertEqual(self.item.quantity_accepted, 10)
        self.assertEqual(self.item.quantity_reserved, 10)

    def test_other_suggestion_holds_are_not_released(self):
        other = _make_suggestion(self.client_user)
        other_item = _make_item(other, self.product, suggested=6, accepted=6)
        _hold(other_item, 6)
        self.product.refresh_from_db()
        self.assertEqual(self.product.reserved_quantity, 16)

        refresh_restock_suggestion_items(self.suggestion)

        other_item.refresh_from_db()
        self.item.refresh_from_db()
        self.product.refresh_from_db()
        self.assertEqual(other_item.quantity_reserved, 6)
        self.assertTrue(_active_rows(restock_suggestion_item=other_item).exists())
        # The other suggestion is unapproved, so its 6 sold is outstanding
        # deficit here: 10 + 6 requested, capped at the 14 left after its hold.
        self.assertEqual(self.item.quantity_suggested, 14)
        self.assertEqual(self.item.quantity_reserved, 14)
        self.assertEqual(self.product.reserved_quantity, 20)

    def test_refresh_deletes_unmatched_lines(self):
        unmatched = RestockSuggestionItem.objects.create(
            restock_suggestion=self.suggestion,
            ordering=1,
            product=None,
            product_name="Unknown Tee",
            toast_product_identifier="Unknown Tee",
            quantity_sold=3,
            quantity_suggested=3,
            quantity_accepted=3,
        )

        refresh_restock_suggestion_items(self.suggestion)

        self.assertFalse(
            RestockSuggestionItem.objects.filter(pk=unmatched.pk).exists()
        )
        self.item.refresh_from_db()
        self.product.refresh_from_db()
        self.assertEqual(self.suggestion.items.count(), 1)
        self.assertEqual(self.item.quantity_suggested, 10)
        self.assertEqual(self.item.quantity_reserved, 10)
        self.assertEqual(self.product.reserved_quantity, 10)

    def test_refresh_keeps_not_in_scout_lines(self):
        not_in_scout = RestockSuggestionItem.objects.create(
            restock_suggestion=self.suggestion,
            ordering=1,
            product=None,
            product_name="Unknown Tee",
            toast_product_identifier="Unknown Tee",
            quantity_sold=3,
            quantity_suggested=0,
            quantity_accepted=0,
            is_active=False,
            reject_reason=RestockRejectReasonChoices.NOT_IN_SCOUT,
        )

        refresh_restock_suggestion_items(self.suggestion)

        not_in_scout.refresh_from_db()
        self.assertFalse(not_in_scout.is_active)
        self.assertEqual(
            not_in_scout.reject_reason, RestockRejectReasonChoices.NOT_IN_SCOUT
        )
        self.assertEqual(not_in_scout.quantity_suggested, 0)
        self.assertEqual(not_in_scout.quantity_reserved, 0)
        self.assertEqual(self.suggestion.items.count(), 2)

    def test_refresh_leaves_discontinued_lines_inactive(self):
        _set_stock(self.product, 20)
        self.item.is_active = False
        self.item.reject_reason = RestockRejectReasonChoices.DISCONTINUED
        self.item.quantity_suggested = 0
        self.item.quantity_accepted = 0
        self.item.save()

        refresh_restock_suggestion_items(self.suggestion)

        self.item.refresh_from_db()
        self.product.refresh_from_db()
        self.assertFalse(self.item.is_active)
        self.assertEqual(
            self.item.reject_reason, RestockRejectReasonChoices.DISCONTINUED
        )
        self.assertEqual(self.item.quantity_suggested, 0)
        self.assertEqual(self.item.quantity_reserved, 0)
        self.assertEqual(self.product.reserved_quantity, 0)

    def _approved_suggestion_for_product(self, *, sold, accepted):
        """Approved suggestion for the same product, without holds."""
        approved = _make_suggestion(self.client_user)
        item = _make_item(approved, self.product, suggested=sold, accepted=accepted)
        RestockSuggestion.objects.filter(pk=approved.pk).update(
            status=RestockSuggestionStatusChoices.APPROVED
        )
        return item

    def test_positive_deficit_is_added_to_suggested_quantity(self):
        self._approved_suggestion_for_product(sold=8, accepted=3)

        refresh_restock_suggestion_items(self.suggestion)

        self.item.refresh_from_db()
        self.product.refresh_from_db()
        # 10 sold on this line plus the 5 approved short on the other one.
        self.assertTrue(self.item.is_active)
        self.assertEqual(self.item.quantity_suggested, 15)
        self.assertEqual(self.item.quantity_accepted, 15)
        self.assertEqual(self.item.quantity_reserved, 15)
        self.assertEqual(self.product.reserved_quantity, 15)

    def test_negative_deficit_rejects_line_as_overstock(self):
        self._approved_suggestion_for_product(sold=2, accepted=9)

        refresh_restock_suggestion_items(self.suggestion)

        self.item.refresh_from_db()
        self.product.refresh_from_db()
        self.assertFalse(self.item.is_active)
        self.assertEqual(self.item.reject_reason, RestockRejectReasonChoices.OVERSTOCK)
        self.assertEqual(self.item.quantity_suggested, 0)
        self.assertEqual(self.item.quantity_accepted, 0)
        self.assertEqual(self.item.quantity_reserved, 0)
        self.assertEqual(self.product.reserved_quantity, 0)

    def test_overstock_line_revives_when_deficit_turns_positive(self):
        approved_item = self._approved_suggestion_for_product(sold=2, accepted=9)

        refresh_restock_suggestion_items(self.suggestion)
        self.item.refresh_from_db()
        self.assertEqual(self.item.reject_reason, RestockRejectReasonChoices.OVERSTOCK)

        RestockSuggestionItem.objects.filter(pk=approved_item.pk).update(
            quantity_accepted=0
        )
        self.suggestion.refresh_from_db()
        refresh_restock_suggestion_items(self.suggestion)

        self.item.refresh_from_db()
        self.product.refresh_from_db()
        self.assertTrue(self.item.is_active)
        self.assertEqual(self.item.reject_reason, "")
        self.assertEqual(self.item.quantity_suggested, 12)
        self.assertEqual(self.item.quantity_accepted, 12)
        self.assertEqual(self.item.quantity_reserved, 12)
        self.assertEqual(self.product.reserved_quantity, 12)


class RefreshRestockSuggestionApiTests(APITestCase):
    url_template = "/api/v1/client/restock-suggestions/{pk}/refresh/"

    def setUp(self):
        _ensure_jacqueline()
        self.staff = User.objects.create_user(
            email=f"staff{_uid()}@example.com",
            username=f"staff{_uid()}",
            name="Staff",
            password="testpass",
            role=UserRoleChoices.ADMIN,
        )
        self.client_user = _make_client_user()
        self.product = _make_product(self.client_user, stock=20)
        self.suggestion = _make_suggestion(self.client_user)
        self.item = _make_item(
            self.suggestion, self.product, suggested=10, accepted=10
        )
        _hold(self.item, 10)
        self.client.force_authenticate(user=self.staff)

    def _url(self, pk=None):
        return self.url_template.format(pk=pk or self.suggestion.pk)

    def test_refresh_pending_returns_updated_quantities(self):
        _set_stock(self.product, 4)

        response = self.client.post(self._url())

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        line = response.data["items"][0]
        self.assertEqual(line["quantity_suggested"], 4)
        self.assertEqual(line["quantity_accepted"], 4)
        self.assertEqual(line["quantity_reserved"], 4)
        self.item.refresh_from_db()
        self.assertEqual(self.item.quantity_suggested, 4)

    def test_refresh_email_sent_returns_400(self):
        RestockSuggestion.objects.filter(pk=self.suggestion.pk).update(
            status=RestockSuggestionStatusChoices.EMAIL_SENT
        )

        response = self.client.post(self._url())

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.item.refresh_from_db()
        self.assertEqual(self.item.quantity_suggested, 10)
        self.assertEqual(self.item.quantity_reserved, 10)

    def test_refresh_approved_returns_400(self):
        RestockSuggestion.objects.filter(pk=self.suggestion.pk).update(
            status=RestockSuggestionStatusChoices.APPROVED
        )

        response = self.client.post(self._url())

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.item.refresh_from_db()
        self.assertEqual(self.item.quantity_suggested, 10)
        self.assertEqual(self.item.quantity_reserved, 10)

