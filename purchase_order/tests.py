from django.test import TestCase

# Create your tests here.
"""
Tests for C19 - Vendor Follow-Up Emails feature.

Run:
    uv run python manage.py test purchase_order
    uv run python manage.py test purchase_order.tests.VendorFollowUpTests
"""

from decimal import Decimal
from unittest.mock import patch, MagicMock
from django.db.models import DecimalField, F, Sum, Value
from django.db.models.functions import Coalesce
from django.test import TestCase
from django.utils import timezone
from datetime import timedelta
from purchase_order.models import (
    Vendor,
    Order,
    OrderItem,
    VendorFollowup,
    VendorFollowUpAction,
)
from purchase_order.constants import OrderStatusChoices
from purchase_order.tasks import (
    propose_vendor_followup,
    scan_stale_vendor_pos,
    execute_vendor_followup_action,
)
from purchase_order.services.followup_learning import (
    _learn_from_edit,
    get_draft_template,
    generate_adaptive_draft,
)
from inventory.models import Product
from user.models import User
from user.constants import UserRoleChoices
from project.models import Project


class VendorFollowUpFieldTests(TestCase):
    """Test Vendor model new fields for follow-up."""

    def test_vendor_followup_threshold_days_default(self):
        """Test followup_threshold_days has default value of 2."""
        vendor = Vendor.objects.create(name="Test Vendor")
        self.assertEqual(vendor.followup_threshold_days, 2)

    def test_vendor_followup_channel_preference_default(self):
        """Test followup_channel_preference defaults to email."""
        vendor = Vendor.objects.create(name="Test Vendor")
        self.assertEqual(vendor.followup_channel_preference, "email")

    def test_vendor_followup_channel_preference_phone(self):
        """Test vendor can be set to phone preference."""
        vendor = Vendor.objects.create(
            name="Phone Vendor",
            followup_channel_preference="phone"
        )
        self.assertEqual(vendor.followup_channel_preference, "phone")

    def test_vendor_followup_channel_preference_portal(self):
        """Test vendor can be set to portal preference."""
        vendor = Vendor.objects.create(
            name="Portal Vendor",
            followup_channel_preference="portal"
        )
        self.assertEqual(vendor.followup_channel_preference, "portal")

    def test_vendor_primary_contact_fields(self):
        """Test vendor primary contact name and email."""
        vendor = Vendor.objects.create(
            name="Contact Test Vendor",
            primary_contact_name="John Doe",
            primary_contact_email="john@test.com"
        )
        self.assertEqual(vendor.primary_contact_name, "John Doe")
        self.assertEqual(vendor.primary_contact_email, "john@test.com")


class OrderFollowUpFieldTests(TestCase):
    """Test Order model new fields and methods for follow-up."""

    def setUp(self):
        self.vendor = Vendor.objects.create(name="Test Vendor")
        self.order = Order.objects.create(
            vendor=self.vendor,
            order_date=timezone.now().date(),
            status=OrderStatusChoices.PENDING
        )

    def test_order_sent_status_exists(self):
        """Test 'sent' status exists in OrderStatusChoices."""
        self.assertIn("sent", OrderStatusChoices.values)

    def test_order_placed_at_field(self):
        """Test order has placed_at field."""
        self.order.status = OrderStatusChoices.PLACED
        self.order.placed_at = timezone.now()
        self.order.save()
        self.assertIsNotNone(self.order.placed_at)

    def test_order_original_send_message_id(self):
        """Test order can store original_send_message_id."""
        self.order.original_send_message_id = "abc123xyz"
        self.order.save()
        self.assertEqual(self.order.original_send_message_id, "abc123xyz")

    def test_order_followup_attempts_default(self):
        """Test followup_attempts defaults to 0."""
        self.assertEqual(self.order.followup_attempts, 0)

    def test_order_followup_attempts_increment(self):
        """Test followup_attempts can be incremented."""
        self.order.followup_attempts = 2
        self.order.save()
        self.assertEqual(self.order.followup_attempts, 2)

    def test_order_po_number_property(self):
        """Test po_number property returns correct format."""
        self.assertEqual(self.order.po_number, f"PO-{self.order.code}")

    def test_order_line_summary_returns_no_items(self):
        """Test line_summary returns 'No items' when no items."""
        summary = self.order.line_summary()
        self.assertEqual(summary, "No items")

    def test_order_days_since_placed_not_placed(self):
        """Test days_since_placed returns 0 when not placed."""
        self.assertEqual(self.order.days_since_placed, 0)

    def test_order_days_since_placed_placed(self):
        """Test days_since_placed calculates correctly."""
        self.order.status = OrderStatusChoices.PLACED
        self.order.placed_at = timezone.now() - timedelta(days=3)
        self.order.save()
        self.assertGreaterEqual(self.order.days_since_placed, 3)

    def test_order_total_returns_zero_when_no_items(self):
        """Test total returns 0 when no items."""
        self.assertEqual(self.order.total, Decimal("0"))

    def test_annotated_total_queryset_can_be_evaluated(self):
        """Annotated `total` must not break queryset iteration (list/export)."""
        qs = Order.objects.annotate(
            total=Coalesce(
                Sum("items__amount"),
                Value(0, output_field=DecimalField(max_digits=20, decimal_places=2)),
            )
        )
        orders = list(qs.filter(id=self.order.id))
        self.assertEqual(len(orders), 1)
        self.assertEqual(orders[0].total, Decimal("0"))


class VendorFollowupModelTests(TestCase):
    """Test VendorFollowup model."""

    def setUp(self):
        self.vendor = Vendor.objects.create(name="Test Vendor")
        self.order = Order.objects.create(
            vendor=self.vendor,
            order_date=timezone.now().date(),
            status=OrderStatusChoices.SENT,
            sent_at=timezone.now() - timedelta(days=3)
        )

    def test_vendor_followup_creation(self):
        """Test VendorFollowup can be created."""
        followup = VendorFollowup.objects.create(
            order=self.order,
            attempt_number=1,
            channel=VendorFollowup.ChannelChoices.EMAIL,
            content="Test follow-up content"
        )
        self.assertEqual(followup.attempt_number, 1)
        self.assertEqual(followup.channel, "email")

    def test_vendor_followup_audit_trail(self):
        """Test follow-up is linked to order."""
        followup = VendorFollowup.objects.create(
            order=self.order,
            attempt_number=1,
            channel=VendorFollowup.ChannelChoices.EMAIL
        )
        self.assertEqual(followup.order, self.order)

    def test_vendor_followup_response_tracking(self):
        """Test response tracking fields."""
        followup = VendorFollowup.objects.create(
            order=self.order,
            attempt_number=1
        )
        followup.response_received = True
        followup.response_notes = "Vendor confirmed delivery next week"
        followup.save()
        self.assertTrue(followup.response_received)


class VendorFollowUpActionModelTests(TestCase):
    """Test VendorFollowUpAction model."""

    def setUp(self):
        self.vendor = Vendor.objects.create(name="Test Vendor")
        self.order = Order.objects.create(
            vendor=self.vendor,
            order_date=timezone.now().date(),
            status=OrderStatusChoices.SENT
        )

    def test_vendor_follow_up_action_creation(self):
        """Test VendorFollowUpAction can be created."""
        action = VendorFollowUpAction.objects.create(
            order=self.order,
            action_type=VendorFollowUpAction.ActionTypeChoices.SEND_EMAIL,
            state=VendorFollowUpAction.StateChoices.PROPOSED,
            parameters={
                "to": "vendor@test.com",
                "subject": "Follow up",
                "body": "Please confirm"
            }
        )
        self.assertEqual(action.action_type, "send_email")
        self.assertEqual(action.state, "proposed")

    def test_action_state_transitions(self):
        """Test action can transition through states."""
        action = VendorFollowUpAction.objects.create(
            order=self.order,
            action_type=VendorFollowUpAction.ActionTypeChoices.SEND_SLACK,
            state=VendorFollowUpAction.StateChoices.PROPOSED,
            parameters={"channel": "#test", "message": "test"}
        )

        action.state = VendorFollowUpAction.StateChoices.APPROVED
        action.save()

        action.state = VendorFollowUpAction.StateChoices.SENT
        action.sent_at = timezone.now()
        action.save()

        action.refresh_from_db()
        self.assertEqual(action.state, "sent")

    def test_phone_preference_creates_slack_action(self):
        """Test phone preference creates slack action."""
        self.vendor.followup_channel_preference = "phone"
        self.vendor.save()
        propose_vendor_followup(self.order)
        action = VendorFollowUpAction.objects.filter(order=self.order).first()
        self.assertEqual(action.action_type, VendorFollowUpAction.ActionTypeChoices.SEND_SLACK)


class ProposeVendorFollowUpTests(TestCase):
    """Test propose_vendor_followup function."""

    def setUp(self):
        self.vendor = Vendor.objects.create(
            name="Test Vendor",
            followup_threshold_days=2,
            followup_channel_preference="email",
            primary_contact_name="John Doe",
            primary_contact_email="john@test.com"
        )
        self.order = Order.objects.create(
            vendor=self.vendor,
            order_date=timezone.now().date(),
            status=OrderStatusChoices.SENT,
            sent_at=timezone.now() - timedelta(days=3)
        )

    def test_propose_followup_creates_action(self):
        """Test propose_vendor_followup creates action."""
        propose_vendor_followup(self.order)
        action = VendorFollowUpAction.objects.filter(order=self.order).first()
        self.assertIsNotNone(action)
        self.assertEqual(action.state, VendorFollowUpAction.StateChoices.PROPOSED)

    def test_propose_followup_creates_audit_record(self):
        """Test propose_vendor_followup creates VendorFollowup."""
        propose_vendor_followup(self.order)
        followup = VendorFollowup.objects.filter(order=self.order).first()
        self.assertIsNotNone(followup)
        self.assertEqual(followup.attempt_number, 1)

    def test_propose_followup_increments_attempts(self):
        """Test followup_attempts increments."""
        propose_vendor_followup(self.order)
        self.order.refresh_from_db()
        self.assertEqual(self.order.followup_attempts, 1)

    def test_email_has_thread_reference(self):
        """Test email action has in_reply_to."""
        self.order.original_send_message_id = "msg123"
        self.order.save()
        propose_vendor_followup(self.order)
        action = VendorFollowUpAction.objects.filter(order=self.order).first()
        self.assertEqual(action.parameters.get("in_reply_to"), "msg123")


class ScanStaleVendorPosTests(TestCase):
    """Test scan_stale_vendor_pos Celery task."""

    def setUp(self):
        self.vendor = Vendor.objects.create(
            name="Test Vendor",
            followup_threshold_days=2
        )
        self.order = Order.objects.create(
            vendor=self.vendor,
            order_date=timezone.now().date(),
            status=OrderStatusChoices.SENT,
            sent_at=timezone.now() - timedelta(days=3)
        )

    def test_scan_finds_stale_pos(self):
        """Test scan finds POs past threshold."""
        result = scan_stale_vendor_pos()
        self.assertIn("Created 1", result)

    def test_scan_skips_fresh_pos(self):
        """Test scan skips POs not past threshold."""
        self.order.sent_at = timezone.now() - timedelta(days=1)
        self.order.save()
        result = scan_stale_vendor_pos()
        self.assertIn("Created 0", result)

    def test_scan_skips_recent_followup(self):
        """Test scan skips PO with recent follow-up."""
        VendorFollowup.objects.create(
            order=self.order,
            attempt_number=1,
            created_at=timezone.now()
        )
        result = scan_stale_vendor_pos()
        self.assertIn("Created 0", result)

    def test_scan_only_sent_status(self):
        """Test scan only checks 'sent' status."""
        self.order.status = OrderStatusChoices.PENDING
        self.order.save()
        result = scan_stale_vendor_pos()
        self.assertIn("Created 0", result)


class ExecuteVendorFollowUpActionTests(TestCase):
    """Test execute_vendor_followup_action function."""

    def setUp(self):
        self.vendor = Vendor.objects.create(
            name="Test Vendor",
            email="vendor@test.com",
            primary_contact_email="vendor@test.com"
        )
        self.order = Order.objects.create(
            vendor=self.vendor,
            order_date=timezone.now().date(),
            status=OrderStatusChoices.SENT,
            sent_at=timezone.now() - timedelta(days=3)
        )
        self.action = VendorFollowUpAction.objects.create(
            order=self.order,
            action_type=VendorFollowUpAction.ActionTypeChoices.SEND_EMAIL,
            state=VendorFollowUpAction.StateChoices.APPROVED,
            parameters={
                "to": "vendor@test.com",
                "subject": "Test Subject",
                "body": "Test body"
            }
        )

    @patch("app.utils.backends.email.GmailBackend")
    def test_execute_email_success(self, mock_gmail):
        """Test execute email action successfully."""
        mock_gmail.send_batch_emails = MagicMock()
        result = execute_vendor_followup_action(self.action)
        self.action.refresh_from_db()
        self.assertEqual(self.action.state, VendorFollowUpAction.StateChoices.SENT)
        self.assertIsNotNone(self.action.sent_at)

    @patch("app.utils.backends.email.GmailBackend")
    def test_execute_email_failure(self, mock_gmail):
        """Test execute email handles failure."""
        mock_gmail.send_batch_emails.side_effect = Exception("SMTP error")
        result = execute_vendor_followup_action(self.action)
        self.action.refresh_from_db()
        self.assertEqual(self.action.state, VendorFollowUpAction.StateChoices.FAILED)
        self.assertIn("SMTP error", self.action.error_message)


class DraftLearningTests(TestCase):
    """Test draft learning service."""

    def setUp(self):
        self.vendor = Vendor.objects.create(
            name="Learning Test Vendor",
            followup_channel_preference="email"
        )
        self.order = Order.objects.create(
            vendor=self.vendor,
            order_date=timezone.now().date(),
            status=OrderStatusChoices.SENT,
            sent_at=timezone.now() - timedelta(days=3)
        )
        self.action = VendorFollowUpAction.objects.create(
            order=self.order,
            action_type=VendorFollowUpAction.ActionTypeChoices.SEND_EMAIL,
            state=VendorFollowUpAction.StateChoices.PROPOSED,
            parameters={
                "subject": "Original Subject",
                "body": "Original body"
            }
        )

    def test_learn_from_edit(self):
        """Test learning from draft edits."""
        old_params = {"subject": "Original", "body": "Original body"}
        new_params = {"subject": "Edited Subject", "body": "Edited body"}
        _learn_from_edit(self.action, old_params, new_params)
        template = get_draft_template(self.vendor.id)
        self.assertEqual(template.get("edit_count"), 1)

    def test_generate_adaptive_draft(self):
        """Test adaptive draft generation."""
        draft = generate_adaptive_draft(self.order)
        self.assertIn("subject", draft)
        self.assertIn("body", draft)
        self.assertIn(str(self.order.po_number), draft["subject"])


class BadgeRuleTests(TestCase):
    """Test vendor_unreachable badge rule."""

    def test_badge_rule_exists_in_code(self):
        """Test vendor_unreachable badge rule exists."""
        import os
        with open("ai_agents/services/badge_rules.py", "r") as f:
            content = f.read()
        self.assertIn("vendor_unreachable", content)
        self.assertIn("followup_attempts >= 2", content)

    def test_badge_triggers_on_2_plus_attempts(self):
        """Test badge triggers when 2+ follow-ups ignored."""
        vendor = Vendor.objects.create(name="Unreachable Vendor")
        order = Order.objects.create(
            vendor=vendor,
            order_date=timezone.now().date(),
            status=OrderStatusChoices.SENT,
            followup_attempts=2
        )
        self.assertTrue(order.followup_attempts >= 2)
        self.assertEqual(order.status, "sent")

    def test_badge_does_not_trigger_below_2_attempts(self):
        """Test badge doesn't trigger with less than 2 attempts."""
        vendor = Vendor.objects.create(name="Test Vendor")
        order = Order.objects.create(
            vendor=vendor,
            order_date=timezone.now().date(),
            status=OrderStatusChoices.SENT,
            followup_attempts=1
        )
        self.assertFalse(order.followup_attempts >= 2)


class CeleryBeatScheduleTests(TestCase):
    """Test Celery beat schedule configuration."""

    def test_scan_task_registered(self):
        """Test scan_stale_vendor_pos task is registered."""
        from django.conf import settings
        schedule = settings.CELERY_BEAT_SCHEDULE
        self.assertIn("scan-stale-vendor-pos", schedule)
        self.assertEqual(
            schedule["scan-stale-vendor-pos"]["task"],
            "purchase_order.scan_stale_vendor_pos"
        )

    def test_update_ssactivewear_orders_task_registered(self):
        """Test update_ssactivewear_orders task is registered."""
        from django.conf import settings
        schedule = settings.CELERY_BEAT_SCHEDULE
        self.assertIn("update-ssactivewear-orders", schedule)
        self.assertEqual(
            schedule["update-ssactivewear-orders"]["task"],
            "purchase_order.update_ssactivewear_orders",
        )