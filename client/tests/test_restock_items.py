"""Tests for RestockSuggestionItem persistence, nested API, and reporting."""

import uuid
from decimal import Decimal
from unittest.mock import patch

import pandas as pd
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.utils import timezone
from rest_framework.request import Request
from rest_framework.test import APIRequestFactory

from client.constants import (
    RestockRejectReasonChoices,
    RestockSuggestionStatusChoices,
)
from client.models import Company, OrderItem, RestockSuggestion, RestockSuggestionItem
# Importing client.serializers first hits a project↔client serializer cycle;
# project.serializers must be fully loaded so ProjectMiniSerializer is available.
import project.serializers  # noqa: F401
from client.serializers.restock_suggestion import RestockSuggestionSerializer
from client.services.hattie_b import (
    DEFICIT_DF_COLUMNS,
    build_restock_suggestions_for_deficit_data,
    create_restock_suggestions_from_pmix_data,
    get_deficit_quantity_df_for_client,
    load_compound_restock_suggestions_with_product_information,
)
from inventory.constants import ReservationStatusChoices, VariantTypeChoices
from inventory.models import (
    FinishedProduct,
    InventoryLocation,
    InventoryReservation,
    Location,
)
from report.views.merch_sales_restock import MerchSalesRestockReportViewSet
from user.constants import UserRoleChoices
from user.models import User


def _uid():
    return uuid.uuid4().hex[:8]


def _ensure_staff(email, username, name):
    if not User.objects.filter(email=email).exists():
        User.objects.create_user(
            email=email,
            username=username,
            name=name,
            password="testpass",
            role=UserRoleChoices.OTHER,
        )


def _client_user(*, company=None):
    _ensure_staff("jacqueline@wearelfb.com", "jacqueline", "Jacqueline")
    uid = _uid()
    return User.objects.create_user(
        email=f"client{uid}@example.com",
        username=f"client{uid}",
        name=f"Client {uid}",
        password="testpass",
        role=UserRoleChoices.CLIENT,
        company=company,
    )


def _product(client, *, stock=20, name=None, unit_cost=Decimal("4")):
    product = FinishedProduct.objects.create(
        name=name or f"Product {_uid()}",
        client=client,
        is_active=True,
        variant_type=VariantTypeChoices.FINISHED,
        unit_price=Decimal("10"),
        unit_cost=unit_cost,
    )
    InventoryLocation.objects.create(
        product=product,
        location=Location.get_default_location(),
        quantity=stock,
    )
    return product


def _suggestion(client, status=RestockSuggestionStatusChoices.PENDING):
    return RestockSuggestion.objects.create(
        client=client,
        status=status,
        date=timezone.localdate(),
    )


class NestedSerializerUpsertTests(TestCase):
    def setUp(self):
        self.client_user = _client_user()
        self.product = _product(self.client_user, name="Tee")
        self.suggestion = _suggestion(self.client_user)
        self.item = RestockSuggestionItem.objects.create(
            restock_suggestion=self.suggestion,
            product=self.product,
            product_name="Tee",
            toast_product_identifier="Tee",
            quantity_sold=4,
            quantity_suggested=4,
            quantity_accepted=4,
            ordering=0,
        )

    def test_representation_keeps_legacy_keys_and_adds_id(self):
        data = RestockSuggestionSerializer(self.suggestion).data
        line = data["items"][0]
        self.assertEqual(line["id"], self.item.pk)
        self.assertEqual(line["product_id"], self.product.pk)
        self.assertEqual(line["product_name"], "Tee")
        self.assertEqual(line["quantity_sold"], 4)
        self.assertEqual(line["quantity_suggested"], 4)
        self.assertEqual(line["quantity_accepted"], 4)
        self.assertEqual(line["quantity_reserved"], 0)
        self.assertTrue(line["is_active"])
        self.assertIn("product", line)
        self.assertEqual(line["product"]["id"], self.product.pk)
        self.assertIn("quantity_available", line["product"])

    def test_update_existing_line_by_id(self):
        serializer = RestockSuggestionSerializer(
            self.suggestion,
            data={
                "items": [
                    {
                        "id": self.item.pk,
                        "product_id": self.product.pk,
                        "quantity_accepted": 2,
                        "quantity_suggested": 4,
                    }
                ]
            },
            partial=True,
        )
        self.assertTrue(serializer.is_valid(), serializer.errors)
        serializer.save()

        self.item.refresh_from_db()
        self.assertEqual(self.item.quantity_accepted, 2)
        self.assertEqual(self.suggestion.items.count(), 1)
        self.product.refresh_from_db()
        self.assertEqual(self.product.reserved_quantity, 2)

    def test_update_after_with_items_prefetch(self):
        suggestion = RestockSuggestion.objects.with_items().get(pk=self.suggestion.pk)
        serializer = RestockSuggestionSerializer(
            suggestion,
            data={
                "items": [
                    {
                        "id": self.item.pk,
                        "product_id": self.product.pk,
                        "quantity_accepted": 2,
                        "quantity_suggested": 4,
                    }
                ]
            },
            partial=True,
        )
        self.assertTrue(serializer.is_valid(), serializer.errors)
        serializer.save()

        self.item.refresh_from_db()
        self.assertEqual(self.item.quantity_accepted, 2)
        self.product.refresh_from_db()
        self.assertEqual(self.product.reserved_quantity, 2)

    def test_add_and_remove_lines(self):
        extra = _product(self.client_user, name="Hat", stock=8)
        serializer = RestockSuggestionSerializer(
            self.suggestion,
            data={
                "items": [
                    {
                        "id": self.item.pk,
                        "product_id": self.product.pk,
                        "quantity_accepted": 4,
                    },
                    {
                        "product_id": extra.pk,
                        "product_name": "Hat",
                        "quantity_suggested": 3,
                        "quantity_accepted": 3,
                    },
                ]
            },
            partial=True,
        )
        self.assertTrue(serializer.is_valid(), serializer.errors)
        serializer.save()
        self.assertEqual(self.suggestion.items.count(), 2)

        remaining = self.suggestion.items.get(product=extra)
        serializer = RestockSuggestionSerializer(
            self.suggestion,
            data={"items": [{"id": remaining.pk, "product_id": extra.pk}]},
            partial=True,
        )
        self.assertTrue(serializer.is_valid(), serializer.errors)
        serializer.save()

        self.assertEqual(self.suggestion.items.count(), 1)
        self.assertEqual(self.suggestion.items.get().product_id, extra.pk)
        self.assertFalse(
            RestockSuggestionItem.objects.filter(pk=self.item.pk).exists()
        )

    def test_deactivate_releases_hold(self):
        serializer = RestockSuggestionSerializer(
            self.suggestion,
            data={
                "items": [
                    {
                        "id": self.item.pk,
                        "product_id": self.product.pk,
                        "quantity_accepted": 4,
                        "is_active": False,
                        "reject_reason": "client_rejected",
                    }
                ]
            },
            partial=True,
        )
        self.assertTrue(serializer.is_valid(), serializer.errors)
        serializer.save()

        self.item.refresh_from_db()
        self.assertFalse(self.item.is_active)
        self.assertEqual(self.item.reject_reason, "client_rejected")
        self.assertEqual(self.item.quantity_reserved, 0)
        self.product.refresh_from_db()
        self.assertEqual(self.product.reserved_quantity, 0)
        location = self.product.inventory_locations.get()
        self.assertEqual(location.quantity, 20)
        self.assertEqual(self.product.total_quantity, 20)

    def _save_items(self, suggestion, items):
        serializer = RestockSuggestionSerializer(
            suggestion, data={"items": items}, partial=True
        )
        self.assertTrue(serializer.is_valid(), serializer.errors)
        serializer.save()
        return serializer

    def test_out_of_stock_reject_zeros_on_hand(self):
        self._save_items(
            self.suggestion,
            [
                {
                    "id": self.item.pk,
                    "product_id": self.product.pk,
                    "quantity_accepted": 4,
                    "is_active": False,
                    "reject_reason": RestockRejectReasonChoices.OUT_OF_STOCK,
                }
            ],
        )

        self.item.refresh_from_db()
        self.assertFalse(self.item.is_active)
        self.assertEqual(
            self.item.reject_reason, RestockRejectReasonChoices.OUT_OF_STOCK
        )
        self.assertEqual(self.item.quantity_reserved, 0)
        location = self.product.inventory_locations.get()
        self.assertEqual(location.quantity, 0)
        self.product.refresh_from_db()
        self.assertEqual(self.product.reserved_quantity, 0)
        self.assertEqual(self.product.total_quantity, 0)
        self.assertEqual(self.product.available_quantity, 0)

    def test_out_of_stock_reject_keeps_other_holds(self):
        self._save_items(
            self.suggestion,
            [
                {
                    "id": self.item.pk,
                    "product_id": self.product.pk,
                    "quantity_accepted": 4,
                }
            ],
        )
        other_suggestion = _suggestion(self.client_user)
        other_item = RestockSuggestionItem.objects.create(
            restock_suggestion=other_suggestion,
            product=self.product,
            product_name="Tee",
            toast_product_identifier="Tee",
            quantity_sold=3,
            quantity_suggested=3,
            quantity_accepted=3,
            ordering=0,
        )
        self._save_items(
            other_suggestion,
            [
                {
                    "id": other_item.pk,
                    "product_id": self.product.pk,
                    "quantity_accepted": 3,
                }
            ],
        )
        self.product.refresh_from_db()
        self.assertEqual(self.product.reserved_quantity, 7)

        self._save_items(
            self.suggestion,
            [
                {
                    "id": self.item.pk,
                    "product_id": self.product.pk,
                    "quantity_accepted": 4,
                    "is_active": False,
                    "reject_reason": RestockRejectReasonChoices.OUT_OF_STOCK,
                }
            ],
        )

        self.item.refresh_from_db()
        other_item.refresh_from_db()
        self.assertEqual(self.item.quantity_reserved, 0)
        self.assertEqual(other_item.quantity_reserved, 3)
        location = self.product.inventory_locations.get()
        self.assertEqual(location.quantity, 0)
        self.assertEqual(location.quantity_reserved, 3)
        self.assertEqual(location.quantity_available, -3)
        self.product.refresh_from_db()
        self.assertEqual(self.product.reserved_quantity, 3)
        self.assertEqual(self.product.total_quantity, 0)
        self.assertEqual(self.product.available_quantity, -3)

    def test_out_of_stock_reject_does_not_rezero_on_repatch(self):
        self._save_items(
            self.suggestion,
            [
                {
                    "id": self.item.pk,
                    "product_id": self.product.pk,
                    "quantity_accepted": 4,
                    "is_active": False,
                    "reject_reason": RestockRejectReasonChoices.OUT_OF_STOCK,
                }
            ],
        )
        location = self.product.inventory_locations.get()
        location.quantity = 20
        location.save()
        self.product.refresh_from_db()
        self.assertEqual(self.product.total_quantity, 20)

        self._save_items(
            self.suggestion,
            [
                {
                    "id": self.item.pk,
                    "product_id": self.product.pk,
                    "is_active": False,
                    "reject_reason": RestockRejectReasonChoices.OUT_OF_STOCK,
                }
            ],
        )

        location.refresh_from_db()
        self.assertEqual(location.quantity, 20)
        self.product.refresh_from_db()
        self.assertEqual(self.product.total_quantity, 20)


class PmixAndApprovalTests(TestCase):
    def setUp(self):
        _ensure_staff("katie@wearelfb.com", "katie", "Katie")
        self.client_user = _client_user()
        self.product = _product(self.client_user, stock=20, name="Pmix Tee")

    @patch(
        "client.services.hattie_b.load_compound_restock_suggestions_with_product_information"
    )
    def test_pmix_create_builds_item_rows_and_holds(self, mock_load):
        mock_load.return_value = {
            self.client_user.pk: [
                RestockSuggestionItem(
                    toast_product_identifier="Pmix Tee",
                    product_id=self.product.pk,
                    product_name="Pmix Tee",
                    quantity_sold=6,
                    quantity_suggested=6,
                    quantity_accepted=6,
                    is_active=True,
                )
            ]
        }

        created = create_restock_suggestions_from_pmix_data(pd.DataFrame())
        self.assertEqual(len(created), 1)
        item = created[0].items.get()
        self.assertEqual(item.product_id, self.product.pk)
        self.assertEqual(item.quantity_accepted, 6)
        self.assertEqual(item.quantity_reserved, 6)
        self.assertEqual(item.ordering, 0)
        self.product.refresh_from_db()
        self.assertEqual(self.product.reserved_quantity, 6)

    @patch(
        "client.services.hattie_b.load_compound_restock_suggestions_with_product_information"
    )
    def test_pmix_create_rejects_invalid_lines_via_model_validation(self, mock_load):
        mock_load.return_value = {
            self.client_user.pk: [
                RestockSuggestionItem(
                    toast_product_identifier="Pmix Tee",
                    product_id=self.product.pk,
                    product_name="Pmix Tee",
                    quantity_sold=6,
                    quantity_suggested=0,
                    quantity_accepted=0,
                    is_active=False,
                    reject_reason="not_a_valid_reason",
                )
            ]
        }

        with self.assertRaises(ValidationError) as ctx:
            create_restock_suggestions_from_pmix_data(pd.DataFrame())

        self.assertIn("reject_reason", ctx.exception.message_dict)
        self.assertFalse(RestockSuggestion.objects.exists())
        self.assertFalse(RestockSuggestionItem.objects.exists())

    @patch("client.services.restock_suggestion.create_packing_slip_file")
    def test_approval_transfers_hold_to_customer_order(self, mock_packing_slip):
        from django.core.files.base import ContentFile

        mock_packing_slip.return_value = ContentFile(b"pdf", name="slip.pdf")
        suggestion = _suggestion(self.client_user)
        RestockSuggestionItem.objects.create(
            restock_suggestion=suggestion,
            product=self.product,
            product_name=self.product.name,
            quantity_sold=5,
            quantity_suggested=5,
            quantity_accepted=5,
        )
        from inventory.services.reservation import sync_restock_item_reservations

        sync_restock_item_reservations(list(suggestion.items.all()))

        suggestion.status = RestockSuggestionStatusChoices.APPROVED
        suggestion.save()

        suggestion.refresh_from_db()
        self.assertIsNotNone(suggestion.customer_order)
        self.assertFalse(
            InventoryReservation.objects.filter(
                restock_suggestion_item__restock_suggestion=suggestion,
                status=ReservationStatusChoices.ACTIVE,
            ).exists()
        )
        co_item = OrderItem.objects.get(order=suggestion.customer_order)
        self.assertEqual(co_item.quantity, 5)
        self.assertEqual(
            InventoryReservation.objects.filter(
                customer_order_item=co_item, status=ReservationStatusChoices.ACTIVE
            )
            .get()
            .quantity,
            5,
        )


class DeficitAndReportTests(TestCase):
    def setUp(self):
        self.company = Company.objects.create(name=f"Co {_uid()}")
        self.client_user = _client_user(company=self.company)
        self.product = _product(self.client_user, name="Report Tee")

    def test_deficit_df_reads_item_rows(self):
        sold = _suggestion(self.client_user)
        RestockSuggestionItem.objects.create(
            restock_suggestion=sold,
            product=self.product,
            toast_product_identifier="Report Tee",
            product_name="Report Tee",
            quantity_sold=10,
            quantity_accepted=0,
        )
        approved = _suggestion(
            self.client_user, status=RestockSuggestionStatusChoices.PENDING
        )
        RestockSuggestionItem.objects.create(
            restock_suggestion=approved,
            product=self.product,
            toast_product_identifier="Report Tee",
            product_name="Report Tee",
            quantity_sold=0,
            quantity_accepted=4,
        )
        RestockSuggestion.objects.filter(pk=approved.pk).update(
            status=RestockSuggestionStatusChoices.APPROVED
        )

        deficit_df = get_deficit_quantity_df_for_client(self.client_user.pk)
        self.assertFalse(deficit_df.empty)
        row = deficit_df.iloc[0]
        self.assertEqual(int(row["quantity_sold_all"]), 10)
        self.assertEqual(int(row["quantity_accepted_approved"]), 4)
        self.assertEqual(int(row["deficit"]), 6)

    def test_deficit_groups_by_product_id_across_toast_names(self):
        suggestion = _suggestion(self.client_user)
        RestockSuggestionItem.objects.create(
            restock_suggestion=suggestion,
            product=self.product,
            toast_product_identifier="Tee A",
            product_name="Tee A",
            quantity_sold=5,
            quantity_accepted=0,
        )
        RestockSuggestionItem.objects.create(
            restock_suggestion=suggestion,
            product=self.product,
            toast_product_identifier="Tee B",
            product_name="Tee B",
            quantity_sold=7,
            quantity_accepted=0,
        )
        RestockSuggestionItem.objects.create(
            restock_suggestion=suggestion,
            product=None,
            toast_product_identifier="Unmatched",
            product_name="Unmatched",
            quantity_sold=9,
            quantity_accepted=0,
        )

        deficit_df = get_deficit_quantity_df_for_client(self.client_user.pk)
        self.assertEqual(len(deficit_df), 1)
        row = deficit_df.iloc[0]
        self.assertEqual(int(row["product_id"]), self.product.pk)
        self.assertEqual(int(row["quantity_sold_all"]), 12)
        self.assertEqual(int(row["quantity_accepted_approved"]), 0)
        self.assertEqual(int(row["deficit"]), 12)

    @patch("client.services.hattie_b.get_products_in_inventory")
    @patch("client.services.hattie_b.get_deficit_quantity_df_for_client")
    def test_unmatched_pmix_lines_are_kept_as_not_in_scout(
        self, mock_deficit, mock_products
    ):
        mock_products.return_value = {
            "Known Tee": {
                "id": self.product.pk,
                "name": "Known Tee",
                "display_name": "Known Tee",
                "image": None,
                "minimum_order_quantity": 1,
                "in_hands_quantity": 20,
                "reserved_quantity": 0,
                "is_active": True,
            }
        }
        mock_deficit.return_value = pd.DataFrame(columns=DEFICIT_DF_COLUMNS)

        result = load_compound_restock_suggestions_with_product_information(
            {
                self.client_user.pk: [
                    RestockSuggestionItem(
                        toast_product_identifier="Known Tee",
                        quantity_sold=4,
                        quantity_suggested=4,
                        quantity_accepted=4,
                    ),
                    RestockSuggestionItem(
                        toast_product_identifier="Unknown Tee",
                        quantity_sold=3,
                        quantity_suggested=3,
                        quantity_accepted=3,
                        gross_amount=Decimal("30.00"),
                    ),
                ]
            }
        )

        items = list(result[self.client_user.pk])
        self.assertEqual(len(items), 2)
        known, unknown = items
        self.assertEqual(known.toast_product_identifier, "Known Tee")
        self.assertEqual(known.product_id, self.product.pk)
        self.assertTrue(known.is_active)
        self.assertEqual(known.quantity_suggested, 4)
        self.assertEqual(known.quantity_accepted, 4)

        self.assertEqual(unknown.toast_product_identifier, "Unknown Tee")
        self.assertIsNone(unknown.product_id)
        self.assertEqual(unknown.product_name, "Unknown Tee")
        self.assertFalse(unknown.is_active)
        self.assertEqual(
            unknown.reject_reason, RestockRejectReasonChoices.NOT_IN_SCOUT
        )
        self.assertEqual(unknown.quantity_sold, 3)
        self.assertEqual(unknown.quantity_suggested, 0)
        self.assertEqual(unknown.quantity_accepted, 0)
        self.assertEqual(unknown.gross_amount, Decimal("30.00"))
        # Unsaved line passes model validation with the new reason.
        unknown.full_clean(exclude=["restock_suggestion", "product"])

    @patch("client.services.hattie_b.get_products_in_inventory")
    @patch("client.services.hattie_b.get_deficit_quantity_df_for_client")
    def test_inactive_product_lines_are_kept_as_discontinued(
        self, mock_deficit, mock_products
    ):
        mock_products.return_value = {
            "Old Tee": {
                "id": self.product.pk,
                "name": "Old Tee",
                "display_name": "Old Tee Display",
                "image": "old.png",
                "minimum_order_quantity": 1,
                "in_hands_quantity": 20,
                "reserved_quantity": 0,
                "is_active": False,
            }
        }
        mock_deficit.return_value = pd.DataFrame(columns=DEFICIT_DF_COLUMNS)

        result = load_compound_restock_suggestions_with_product_information(
            {
                self.client_user.pk: [
                    RestockSuggestionItem(
                        toast_product_identifier="Old Tee",
                        quantity_sold=5,
                        quantity_suggested=5,
                        quantity_accepted=5,
                    ),
                ]
            }
        )

        items = list(result[self.client_user.pk])
        self.assertEqual(len(items), 1)
        line = items[0]
        self.assertEqual(line.product_id, self.product.pk)
        self.assertEqual(line.product_name, "Old Tee Display")
        self.assertEqual(line.image, "old.png")
        self.assertFalse(line.is_active)
        self.assertEqual(line.reject_reason, RestockRejectReasonChoices.DISCONTINUED)
        self.assertEqual(line.quantity_sold, 5)
        self.assertEqual(line.quantity_suggested, 0)
        self.assertEqual(line.quantity_accepted, 0)
        self.assertEqual(line.desired_reserved_quantity, 0)
        line.full_clean(exclude=["restock_suggestion", "product"])
        # No in-memory reservation should have been taken for a discontinued line.
        self.assertEqual(
            mock_products.return_value["Old Tee"]["reserved_quantity"], 0
        )

    @patch("client.services.hattie_b.get_products_in_inventory")
    def test_discontinued_products_are_not_resuggested_from_deficit(
        self, mock_products
    ):
        # A previously approved-short line for an inactive product must not
        # produce a fresh deficit suggestion.
        RestockSuggestionItem.objects.create(
            restock_suggestion=_suggestion(self.client_user),
            product=self.product,
            product_name="Old Tee",
            toast_product_identifier="Old Tee",
            quantity_sold=12,
            quantity_suggested=12,
            quantity_accepted=12,
        )
        mock_products.return_value = {
            self.product.pk: {
                "name": "Old Tee",
                "minimum_order_quantity": 1,
                "in_hands_quantity": 20,
                "reserved_quantity": 0,
                "is_active": False,
            }
        }

        deficit_df = get_deficit_quantity_df_for_client(self.client_user.pk)
        self.assertEqual(int(deficit_df.iloc[0]["deficit"]), 12)
        self.assertEqual(build_restock_suggestions_for_deficit_data(deficit_df), [])

    def test_merch_sales_restock_aggregates_item_join(self):
        suggestion = _suggestion(self.client_user)
        RestockSuggestionItem.objects.create(
            restock_suggestion=suggestion,
            product=self.product,
            product_name="Report Tee",
            quantity_sold=5,
            quantity_suggested=4,
            quantity_accepted=3,
            gross_amount=Decimal("50.00"),
        )
        RestockSuggestionItem.objects.create(
            restock_suggestion=suggestion,
            product=self.product,
            product_name="Report Tee",
            quantity_sold=2,
            quantity_suggested=1,
            quantity_accepted=1,
            gross_amount=Decimal("20.00"),
            ordering=1,
        )

        factory = APIRequestFactory()
        period = timezone.now().strftime("%B")
        year = timezone.now().year
        view = MerchSalesRestockReportViewSet()
        view.format_kwarg = None
        request = Request(
            factory.get(
                "/",
                {"company": self.company.pk, "period": period, "year": year},
            )
        )
        view.request = request
        response = view.list(request)

        self.assertEqual(response.data["grand_total_quantity_sold"], 7)
        self.assertEqual(response.data["grand_total_quantity_suggested"], 5)
        self.assertEqual(response.data["grand_total_quantity_accepted"], 4)
        self.assertEqual(response.data["grand_total_gross"], 70.0)
        self.assertEqual(len(response.data["results"]), 1)
        self.assertEqual(response.data["results"][0]["total_quantity_sold"], 7)

        request = Request(
            factory.get(
                "/",
                {
                    "company": self.company.pk,
                    "period": period,
                    "year": year,
                    "restock_suggestions_id_list": str(suggestion.pk),
                },
            )
        )
        view.request = request
        products = view.client_wise_product_list(request)
        self.assertEqual(len(products.data), 1)
        self.assertEqual(products.data[0]["quantity_sold"], 7)
        self.assertEqual(products.data[0]["quantity_accepted"], 4)


class SchemaMigrationSmokeTests(TestCase):
    def test_items_is_a_related_manager_not_json(self):
        field_names = {field.name for field in RestockSuggestion._meta.local_fields}
        self.assertNotIn("legacy_items", field_names)
        self.assertNotIn("items", field_names)
        self.assertEqual(
            RestockSuggestion.items.rel.related_model, RestockSuggestionItem
        )

    def test_reservation_source_is_item_not_suggestion(self):
        from inventory.models import InventoryReservation

        self.assertIn("restock_suggestion_item", InventoryReservation.SOURCE_FIELDS)
        self.assertNotIn("restock_suggestion", InventoryReservation.SOURCE_FIELDS)
        field_names = {
            field.name for field in InventoryReservation._meta.local_fields
        }
        self.assertNotIn("restock_suggestion", field_names)
        self.assertIn("restock_suggestion_item", field_names)
