"""
Badge-on-PO vendor ship-date flow tests.

Verifies PO appears in match candidate pool when badge parent is a Purchase Order
and update_po_ship_date can be applied end-to-end.
"""

import os
from datetime import date

os.environ.setdefault("MEILI_MASTER_KEY", "test-master-key-for-tests")
os.environ.setdefault("OPENAI_API_KEY", "test-openai-key-for-tests")

from django.contrib.contenttypes.models import ContentType
from django.test import TestCase

from ai_agents.models import Badge, BadgeType
from ai_agents.services.fireflies_context_actions import FirefliesContextActionProposalService
from ai_agents.services.fireflies_context_execution import FirefliesContextExecutionService
from ai_agents.services.fireflies_context_matching import FirefliesContextMatchingService
from client.constants import OrderStatusChoices
from client.models import Order as ClientOrder
from integration.models import (
    FirefliesContextInjection,
    FirefliesContextInjectionStatus,
    FirefliesContextInitiationSource,
    FirefliesMeeting,
)
from project.models import Project
from purchase_order.constants import OrderStatusChoices as POStatusChoices
from purchase_order.models import Order as PurchaseOrder
from purchase_order.models.vendor import Vendor
from user.constants import UserRoleChoices
from user.models import User

_counter = 0


def _uid():
    global _counter
    _counter += 1
    return _counter


class FirefliesContextBadgePOFlowTests(TestCase):
    def setUp(self):
        uid = _uid()
        self.staff = User.objects.create_user(
            email=f"staff_badge_po_{uid}@example.com",
            username=f"staff_badge_po_{uid}",
            name="Michael Barnes",
            password="Password123",
            role=UserRoleChoices.ADMIN,
            is_active=True,
        )
        self.client_user = User.objects.create_user(
            email=f"client_badge_po_{uid}@hbs.com",
            username=f"client_badge_po_{uid}",
            name="HBs Client",
            password="Password123",
            role=UserRoleChoices.CLIENT,
            is_active=True,
        )
        self.project = Project.objects.create(
            name="HBs Nashville Tees",
            code=f"P{uid}",
            client=self.client_user,
            created_by=self.staff,
        )
        self.client_order = ClientOrder.objects.create(
            client=self.client_user,
            project=self.project,
            status=OrderStatusChoices.IN_PROGRESS,
        )
        self.vendor = Vendor.objects.create(
            name="ThinkThreads",
            email="reyes@thinkthreads.com",
        )
        self.po = PurchaseOrder.objects.create(
            vendor=self.vendor,
            sale_order=self.client_order,
            order_date=date.today(),
            code=87,
            status=POStatusChoices.PLACED,
        )
        po_ct = ContentType.objects.get_for_model(PurchaseOrder)
        badge_ct = ContentType.objects.get_for_model(Badge)
        self.badge = Badge.objects.create(
            badge_type=BadgeType.WARNING,
            description="PO-087 (ThinkThreads) — no confirmation in 4 days",
            rule_key="test_po_badge",
            content_type=po_ct,
            object_id=self.po.id,
            owner=self.staff,
        )
        meeting = FirefliesMeeting.objects.create(
            fireflies_id=f"ff-badge-po-{uid}",
            title="ThinkThreads PO check-in",
            transcript_text="We'll have PO-087 out by Friday",
            ingestion_source="link_attach",
        )
        self.injection = FirefliesContextInjection.objects.create(
            meeting=meeting,
            content_type=badge_ct,
            object_id=self.badge.id,
            status=FirefliesContextInjectionStatus.PENDING,
            initiation_source=FirefliesContextInitiationSource.LINK,
            extracted_items=[
                {
                    "item_id": "po-item-1",
                    "statement": "Vendor confirms PO-087 ships Friday",
                    "speaker": "ThinkThreads Rep",
                    "timestamp": "8:12",
                    "action_type": "vendor_confirmation",
                    "reference_text": "PO-087",
                    "extraction_confidence": 0.9,
                },
            ],
        )

    def test_badge_on_po_matches_purchase_order(self):
        FirefliesContextMatchingService.enrich_injection_items(self.injection)
        self.injection.refresh_from_db()
        item = self.injection.extracted_items[0]
        matched = item.get("matched_object")
        self.assertIsNotNone(matched)
        self.assertEqual(matched["app_label"], "purchase_order")
        self.assertEqual(matched["object_id"], self.po.id)

        FirefliesContextActionProposalService.enrich_proposed_actions(self.injection)
        self.injection.refresh_from_db()
        keys = {
            a["action_key"]
            for a in self.injection.extracted_items[0]["proposed_actions"]
        }
        self.assertIn("update_po_ship_date", keys)

    def test_apply_updates_po_ship_date(self):
        FirefliesContextMatchingService.enrich_injection_items(self.injection)
        self.injection.refresh_from_db()
        FirefliesContextActionProposalService.enrich_proposed_actions(self.injection)
        self.injection.refresh_from_db()
        item = self.injection.extracted_items[0]
        matched = item["matched_object"]
        result = FirefliesContextExecutionService.apply_injection(
            self.injection,
            user=self.staff,
            selections=[
                {
                    "item_id": item["item_id"],
                    "action_key": "update_po_ship_date",
                    "matched_object": matched,
                    "due_date": date(2026, 8, 22),
                },
            ],
        )
        self.assertEqual(result["applied_count"], 1)
        self.po.refresh_from_db()
        self.assertEqual(self.po.due_date, date(2026, 8, 22))

    def test_resolve_related_badge_on_po(self):
        FirefliesContextMatchingService.enrich_injection_items(self.injection)
        self.injection.refresh_from_db()
        item = self.injection.extracted_items[0]
        matched = item["matched_object"]
        FirefliesContextActionProposalService.enrich_proposed_actions(self.injection)
        self.injection.refresh_from_db()
        result = FirefliesContextExecutionService.apply_injection(
            self.injection,
            user=self.staff,
            selections=[
                {
                    "item_id": item["item_id"],
                    "action_key": "resolve_related_badge",
                    "matched_object": matched,
                },
            ],
        )
        self.assertEqual(result["applied_count"], 1)
        self.badge.refresh_from_db()
        self.assertIsNotNone(self.badge.resolved_at)
