"""
Spec §10 evaluation — real transcript fixtures with human labels.

Uses realistic transcript text and fixture-defined extraction output (simulating
LLM responses). Matching and grouping run through the real pipeline code.
"""

import json
import os
from pathlib import Path

os.environ.setdefault("MEILI_MASTER_KEY", "test-master-key-for-tests")
os.environ.setdefault("OPENAI_API_KEY", "test-openai-key-for-tests")

from django.contrib.contenttypes.models import ContentType
from django.test import TestCase
from django.utils import timezone

from ai_agents.services.fireflies_context_matching import FirefliesContextMatchingService
from client.constants import OrderStatusChoices
from client.models import Order as ClientOrder
from integration.models import (
    FirefliesContextInjection,
    FirefliesContextInjectionStatus,
    FirefliesContextInitiationSource,
    FirefliesMeeting,
)
from project.constants import TaskStatusChoices
from project.models import Project, Task
from purchase_order.constants import OrderStatusChoices as POStatusChoices
from purchase_order.models import Order as PurchaseOrder
from purchase_order.models.vendor import Vendor
from social.constants import (
    ConceptStatusChoices,
    ContentStatusChoices,
    FormatChoices,
    PlatformChoices,
)
from social.models import Concept, ContentItem
from user.constants import UserRoleChoices
from user.models import User

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures" / "fireflies_context"

_counter = 0


def _uid():
    global _counter
    _counter += 1
    return _counter


def _load_fixture(name: str) -> dict:
    path = FIXTURES_DIR / f"{name}.json"
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


class FirefliesContextSpec10EvaluationTests(TestCase):
    """Evaluate extraction/matching against labeled transcript fixtures."""

    def setUp(self):
        uid = _uid()
        self.staff = User.objects.create_user(
            email=f"staff_spec10_{uid}@example.com",
            username=f"staff_spec10_{uid}",
            name="Staff",
            password="Password123",
            role=UserRoleChoices.ADMIN,
            is_active=True,
        )
        self.client_user = User.objects.create_user(
            email=f"client_spec10_{uid}@corp.com",
            username=f"client_spec10_{uid}",
            name="HBs Client",
            password="Password123",
            role=UserRoleChoices.CLIENT,
            is_active=True,
        )
        self.project = Project.objects.create(
            name="HBs Restock Q4",
            code=f"P{uid}",
            client=self.client_user,
            created_by=self.staff,
        )
        Task.objects.create(
            project=self.project,
            name="Charcoal Hoodie",
            status=TaskStatusChoices.IN_PROGRESS,
            assignee=self.staff,
        )
        Task.objects.create(
            project=self.project,
            name="Charcoal Nashville Tee",
            status=TaskStatusChoices.IN_PROGRESS,
        )
        self.client_order = ClientOrder.objects.create(
            client=self.client_user,
            project=self.project,
            status=OrderStatusChoices.IN_PROGRESS,
        )
        vendor = Vendor.objects.create(name="ThinkThreads", email="v@thinkthreads.com")
        from datetime import date

        PurchaseOrder.objects.create(
            vendor=vendor,
            sale_order=self.client_order,
            order_date=date.today(),
            code=87,
            status=POStatusChoices.PLACED,
        )
        approve_concept = Concept.objects.create(
            client=self.client_user,
            title="Hot Chicken Reel",
            description="Reel",
            direction="hot chicken",
            format=FormatChoices.REEL,
            platforms=[PlatformChoices.IG_REEL],
            status=ConceptStatusChoices.SENT,
            proposed_by=self.staff,
        )
        reject_concept = Concept.objects.create(
            client=self.client_user,
            title="Parking Lot Vibes",
            description="Parking",
            direction="parking",
            format=FormatChoices.REEL,
            platforms=[PlatformChoices.IG_REEL],
            status=ConceptStatusChoices.SENT,
            proposed_by=self.staff,
        )
        ContentItem.objects.create(
            client=self.client_user,
            concept=approve_concept,
            title="Hot Chicken Reel",
            platform=PlatformChoices.IG_REEL,
            scheduled_at=timezone.now(),
            owner=self.staff,
            status=ContentStatusChoices.IN_PRODUCTION,
        )
        ContentItem.objects.create(
            client=self.client_user,
            concept=reject_concept,
            title="Parking Lot Vibes",
            platform=PlatformChoices.IG_REEL,
            scheduled_at=timezone.now(),
            owner=self.staff,
            status=ContentStatusChoices.IN_PRODUCTION,
        )

    def _run_case(self, fixture_name: str) -> dict:
        case = _load_fixture(fixture_name)
        project_ct = ContentType.objects.get_for_model(Project)
        meeting = FirefliesMeeting.objects.create(
            fireflies_id=f"ff-spec10-{fixture_name}-{_uid()}",
            title=case["name"],
            transcript_text=case["transcript_text"],
            ingestion_source="webhook",
        )
        injection = FirefliesContextInjection.objects.create(
            meeting=meeting,
            content_type=project_ct,
            object_id=self.project.id,
            status=FirefliesContextInjectionStatus.PENDING,
            initiation_source=FirefliesContextInitiationSource.LINK,
            extracted_items=case["extraction_items"],
        )
        FirefliesContextMatchingService.enrich_injection_items(injection)
        injection.refresh_from_db()
        return {"case": case, "injection": injection}

    def test_hbs_restock_match_quality(self):
        result = self._run_case("hbs_restock")
        injection = result["injection"]
        self.assertGreater(len(injection.extracted_items), 0)
        for expected in result["case"]["expected_top_matches"]:
            item = next(
                (
                    i
                    for i in injection.extracted_items
                    if i.get("reference_text") == expected["reference_text"]
                ),
                None,
            )
            if expected.get("match_optional"):
                continue
            self.assertIsNotNone(item)
            matched = item.get("matched_object")
            self.assertIsNotNone(matched, msg=expected["reference_text"])
            if "display_name_contains" in expected:
                self.assertIn(
                    expected["display_name_contains"],
                    matched.get("display_name", ""),
                )

    def test_zero_is_valid_social_meetings(self):
        for _ in range(5):
            result = self._run_case("social_informal")
            self.assertEqual(len(result["injection"].extracted_items), 0)

    def test_spec10_evaluation_metrics_report(self):
        """Aggregate match accuracy across labeled fixtures (§10 evidence)."""
        cases = ["hbs_restock", "vendor_po", "social_review"]
        top1_correct = 0
        top1_total = 0
        for name in cases:
            result = self._run_case(name)
            for expected in result["case"].get("expected_top_matches", []):
                top1_total += 1
                item = next(
                    (
                        i
                        for i in result["injection"].extracted_items
                        if i.get("reference_text") == expected["reference_text"]
                    ),
                    None,
                )
                if not item or not item.get("matched_object"):
                    continue
                matched = item["matched_object"]
                if expected.get("app_label"):
                    if matched.get("app_label") == expected["app_label"]:
                        top1_correct += 1
                elif expected.get("display_name_contains"):
                    if expected["display_name_contains"] in matched.get(
                        "display_name",
                        "",
                    ):
                        top1_correct += 1
                else:
                    top1_correct += 1

        if top1_total:
            accuracy = top1_correct / top1_total
            self.assertGreaterEqual(
                accuracy,
                0.8,
                f"Top-1 match accuracy {accuracy:.0%} below 80% target",
            )
