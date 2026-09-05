"""Tests for Thursday 9 AM CT restock auto-reject."""

import uuid
from unittest.mock import patch

from django.conf import settings
from django.test import TestCase
from django.utils import timezone

from client.constants import RestockSuggestionStatusChoices
from client.models import RestockSuggestion, RestockSuggestionItem
from client.services.restock_suggestion import (
    auto_reject_unapproved_restock_suggestions,
)
from client.services.sales_report_email import (
    build_auto_reject_missed_restock_email,
)
from inventory.constants import VariantTypeChoices
from inventory.models import FinishedProduct, InventoryLocation, Location
from inventory.services.reservation import set_reserved_quantity
from user.constants import UserRoleChoices
from user.models import User


def _uid():
    return uuid.uuid4().hex[:8]


def _make_client_user(name="RestockClient", *, store_name=None):
    uid = _uid()
    user = User.objects.create_user(
        email=f"{name.lower()}{uid}@example.com",
        username=f"{name.lower()}{uid}",
        name=name,
        password="testpass",
        role=UserRoleChoices.CLIENT,
    )
    if store_name is not None:
        user.additional_info = {"toast_store_identifier": store_name}
        user.save(update_fields=["additional_info"])
    return user


def _make_product(client, *, stock=20, name=None):
    product = FinishedProduct.objects.create(
        name=name or f"Product {_uid()}",
        client=client,
        is_active=True,
        variant_type=VariantTypeChoices.FINISHED,
    )
    InventoryLocation.objects.create(
        product=product,
        location=Location.get_default_location(),
        quantity=stock,
    )
    return product


def _hold(item, quantity):
    """Location-level hold for a restock line (what pmix creation produces)."""
    return set_reserved_quantity(
        item.product_id,
        quantity,
        client_id=item.restock_suggestion.client_id,
        restock_suggestion_item=item,
    )


def _make_suggestion(client, status=RestockSuggestionStatusChoices.PENDING, items=None):
    suggestion = RestockSuggestion.objects.create(
        client=client,
        status=status,
        date=timezone.localdate(),
    )
    rows = items or [
        {
            "product_name": "Test Tee",
            "quantity_sold": 1,
            "quantity_suggested": 2,
            "quantity_accepted": 2,
        }
    ]
    for index, row in enumerate(rows):
        RestockSuggestionItem.objects.create(
            restock_suggestion=suggestion,
            ordering=index,
            **row,
        )
    return suggestion


def _first_item(suggestion):
    return suggestion.items.order_by("ordering", "id").first()


class AutoRejectUnapprovedRestockSuggestionsTests(TestCase):
    def setUp(self):
        # Reject notifications notify Jacqueline; create her so the signal succeeds.
        User.objects.create_user(
            email="jacqueline@wearelfb.com",
            username="jacqueline",
            name="Jacqueline",
            password="testpass",
            role=UserRoleChoices.OTHER,
        )
        self.client_user = _make_client_user(store_name="Midtown")

    @patch(
        "client.services.sales_report_email.send_auto_reject_missed_restock_email"
    )
    def test_rejects_open_statuses_and_sets_rejected_at(self, mock_send):
        pending = _make_suggestion(
            self.client_user, RestockSuggestionStatusChoices.PENDING
        )
        email_sent = _make_suggestion(
            self.client_user, RestockSuggestionStatusChoices.EMAIL_SENT
        )
        review = _make_suggestion(
            self.client_user, RestockSuggestionStatusChoices.REVIEW
        )

        result = auto_reject_unapproved_restock_suggestions()

        self.assertEqual(result["rejected_count"], 3)
        self.assertCountEqual(
            result["rejected_ids"], [pending.pk, email_sent.pk, review.pk]
        )

        for suggestion in (pending, email_sent, review):
            suggestion.refresh_from_db()
            self.assertEqual(
                suggestion.status, RestockSuggestionStatusChoices.REJECTED
            )
            self.assertIsNotNone(suggestion.rejected_at)

        # Pending is rejected silently; email only for email_sent / review.
        self.assertEqual(mock_send.call_count, 2)
        emailed_ids = {call.args[0].pk for call in mock_send.call_args_list}
        self.assertEqual(emailed_ids, {email_sent.pk, review.pk})

    @patch(
        "client.services.sales_report_email.send_auto_reject_missed_restock_email"
    )
    def test_keeps_approved_and_client_approved(self, mock_send):
        approved = _make_suggestion(
            self.client_user, RestockSuggestionStatusChoices.PENDING
        )
        client_approved = _make_suggestion(
            self.client_user, RestockSuggestionStatusChoices.PENDING
        )
        # Bypass save() side effects (order creation) for terminal fixtures.
        RestockSuggestion.objects.filter(pk=approved.pk).update(
            status=RestockSuggestionStatusChoices.APPROVED,
            approved_at=timezone.now(),
        )
        RestockSuggestion.objects.filter(pk=client_approved.pk).update(
            status=RestockSuggestionStatusChoices.CLIENT_APPROVED,
            client_approved_at=timezone.now(),
        )

        result = auto_reject_unapproved_restock_suggestions()

        self.assertEqual(result["rejected_count"], 0)
        approved.refresh_from_db()
        client_approved.refresh_from_db()
        self.assertEqual(approved.status, RestockSuggestionStatusChoices.APPROVED)
        self.assertEqual(
            client_approved.status, RestockSuggestionStatusChoices.CLIENT_APPROVED
        )
        mock_send.assert_not_called()

    @patch(
        "client.services.sales_report_email.send_auto_reject_missed_restock_email"
    )
    def test_keeps_already_rejected(self, mock_send):
        rejected = _make_suggestion(
            self.client_user, RestockSuggestionStatusChoices.PENDING
        )
        RestockSuggestion.objects.filter(pk=rejected.pk).update(
            status=RestockSuggestionStatusChoices.REJECTED,
            rejected_at=timezone.now(),
        )
        rejected.refresh_from_db()
        original_rejected_at = rejected.rejected_at

        result = auto_reject_unapproved_restock_suggestions()

        self.assertEqual(result["rejected_count"], 0)
        rejected.refresh_from_db()
        self.assertEqual(rejected.status, RestockSuggestionStatusChoices.REJECTED)
        self.assertEqual(rejected.rejected_at, original_rejected_at)
        mock_send.assert_not_called()

    @patch(
        "client.services.sales_report_email.send_auto_reject_missed_restock_email"
    )
    def test_releases_reserved_quantity(self, mock_send):
        product = _make_product(self.client_user)
        suggestion = _make_suggestion(
            self.client_user,
            RestockSuggestionStatusChoices.PENDING,
            items=[
                {
                    "product": product,
                    "product_name": product.name,
                    "quantity_sold": 5,
                    "quantity_suggested": 5,
                    "quantity_accepted": 5,
                    "toast_product_identifier": product.name,
                }
            ],
        )
        _hold(_first_item(suggestion), 5)
        # An unrelated, already-approved suggestion keeps its own hold of 2.
        other = _make_suggestion(
            self.client_user,
            RestockSuggestionStatusChoices.CLIENT_APPROVED,
            items=[
                {
                    "product": product,
                    "product_name": product.name,
                    "quantity_sold": 2,
                    "quantity_suggested": 2,
                    "quantity_accepted": 2,
                    "toast_product_identifier": product.name,
                }
            ],
        )
        _hold(_first_item(other), 2)

        result = auto_reject_unapproved_restock_suggestions()

        self.assertEqual(result["rejected_count"], 1)
        self.assertEqual(result["rejected_ids"], [suggestion.pk])

        product.refresh_from_db()
        suggestion.refresh_from_db()
        self.assertEqual(
            suggestion.status, RestockSuggestionStatusChoices.REJECTED
        )
        self.assertEqual(product.reserved_quantity, 2)
        self.assertEqual(_first_item(suggestion).quantity_reserved, 0)
        mock_send.assert_not_called()

    @patch(
        "client.services.sales_report_email.send_auto_reject_missed_restock_email"
    )
    def test_pending_reject_skips_missed_restock_email(self, mock_send):
        suggestion = _make_suggestion(
            self.client_user, RestockSuggestionStatusChoices.PENDING
        )

        result = auto_reject_unapproved_restock_suggestions()

        self.assertEqual(result["rejected_count"], 1)
        suggestion.refresh_from_db()
        self.assertEqual(
            suggestion.status, RestockSuggestionStatusChoices.REJECTED
        )
        mock_send.assert_not_called()

    @patch(
        "client.services.sales_report_email.send_auto_reject_missed_restock_email",
        side_effect=ValueError("Toast store identifier is missing"),
    )
    def test_email_failure_does_not_block_rejection(self, mock_send):
        product = _make_product(self.client_user)
        suggestion = _make_suggestion(
            self.client_user,
            RestockSuggestionStatusChoices.EMAIL_SENT,
            items=[
                {
                    "product": product,
                    "product_name": product.name,
                    "quantity_sold": 3,
                    "quantity_suggested": 3,
                    "quantity_accepted": 3,
                    "toast_product_identifier": product.name,
                }
            ],
        )
        _hold(_first_item(suggestion), 3)
        other = _make_suggestion(
            self.client_user,
            RestockSuggestionStatusChoices.CLIENT_APPROVED,
            items=[
                {
                    "product": product,
                    "product_name": product.name,
                    "quantity_sold": 1,
                    "quantity_suggested": 1,
                    "quantity_accepted": 1,
                    "toast_product_identifier": product.name,
                }
            ],
        )
        _hold(_first_item(other), 1)

        result = auto_reject_unapproved_restock_suggestions()

        self.assertEqual(result["rejected_count"], 1)
        suggestion.refresh_from_db()
        product.refresh_from_db()
        self.assertEqual(
            suggestion.status, RestockSuggestionStatusChoices.REJECTED
        )
        self.assertEqual(product.reserved_quantity, 1)
        self.assertEqual(_first_item(suggestion).quantity_reserved, 0)
        mock_send.assert_called_once()


class AutoRejectMissedRestockEmailBuilderTests(TestCase):
    def setUp(self):
        User.objects.create_user(
            email="jacqueline@wearelfb.com",
            username="jacqueline",
            name="Jacqueline",
            password="testpass",
            role=UserRoleChoices.OTHER,
        )
        self.client_user = _make_client_user(store_name="Overton Square")
        self.suggestion = _make_suggestion(self.client_user)

    @patch(
        "client.services.sales_report_email.RESTOCK_SUGGESTION_EMAIL_RECIPIENTS_OVERRIDE",
        ["override1@example.com", "override2@example.com"],
    )
    def test_override_recipients_skip_warehouse_cc(self):
        email = build_auto_reject_missed_restock_email(self.suggestion)

        self.assertEqual(
            email.to, ["override1@example.com", "override2@example.com"]
        )
        self.assertEqual(email.cc, [])
        self.assertEqual(
            email.subject, "Overton Square: no restock order this week"
        )
        self.assertIn("didn&rsquo;t place a restock order this week", email.body)

    @patch(
        "client.services.sales_report_email.RESTOCK_SUGGESTION_EMAIL_RECIPIENTS_OVERRIDE",
        [],
    )
    def test_default_recipients_include_client_and_warehouse_cc(self):
        email = build_auto_reject_missed_restock_email(self.suggestion)

        self.assertEqual(email.to, [self.client_user.email])
        self.assertEqual(email.cc, ["warehouse@wearelfb.com"])


class AutoRejectRestockBeatScheduleTests(TestCase):
    def test_celery_schedule_entry_exists(self):
        schedule = settings.CELERY_BEAT_SCHEDULE
        self.assertIn("auto-reject-unapproved-restock-suggestions", schedule)
        entry = schedule["auto-reject-unapproved-restock-suggestions"]
        self.assertEqual(
            entry["task"], "client.auto_reject_unapproved_restock_suggestions"
        )
        cron = entry["schedule"]
        self.assertEqual(cron.hour, {9})
        self.assertEqual(cron.minute, {0})
        self.assertEqual(cron.day_of_week, {4})
