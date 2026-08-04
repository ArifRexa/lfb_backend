"""Tests for Thursday 9 AM CT restock auto-reject."""

import uuid

from django.conf import settings
from django.test import TestCase
from django.utils import timezone

from client.constants import RestockSuggestionStatusChoices
from client.models import RestockSuggestion
from client.services.restock_suggestion import (
    auto_reject_unapproved_restock_suggestions,
)
from inventory.constants import VariantTypeChoices
from inventory.models import FinishedProduct
from user.constants import UserRoleChoices
from user.models import User


def _uid():
    return uuid.uuid4().hex[:8]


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


def _make_suggestion(client, status=RestockSuggestionStatusChoices.PENDING, **kwargs):
    defaults = {
        "client": client,
        "status": status,
        "date": timezone.localdate(),
        "items": [
            {
                "product_name": "Test Tee",
                "quantity_sold": 1,
                "quantity_suggested": 2,
                "quantity_accepted": 2,
            }
        ],
    }
    defaults.update(kwargs)
    return RestockSuggestion.objects.create(**defaults)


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
        self.client_user = _make_client_user()

    def test_rejects_open_statuses_and_sets_rejected_at(self):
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

    def test_keeps_approved_and_client_approved(self):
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

    def test_keeps_already_rejected(self):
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

    def test_releases_reserved_quantity(self):
        product = _make_product(self.client_user, reserved_quantity=7)
        suggestion = _make_suggestion(
            self.client_user,
            RestockSuggestionStatusChoices.PENDING,
            items=[
                {
                    "product_id": product.pk,
                    "product_name": product.name,
                    "quantity_sold": 5,
                    "quantity_suggested": 5,
                    "quantity_accepted": 5,
                    "quantity_reserved": 5,
                    "toast_product_identifier": product.name,
                }
            ],
        )

        result = auto_reject_unapproved_restock_suggestions()

        self.assertEqual(result["rejected_count"], 1)
        self.assertEqual(result["rejected_ids"], [suggestion.pk])

        product.refresh_from_db()
        suggestion.refresh_from_db()
        self.assertEqual(
            suggestion.status, RestockSuggestionStatusChoices.REJECTED
        )
        self.assertEqual(product.reserved_quantity, 2)
        self.assertEqual(suggestion.items[0]["quantity_reserved"], 0)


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
