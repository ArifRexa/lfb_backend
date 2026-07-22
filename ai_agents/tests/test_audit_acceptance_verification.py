"""
Audit Badge ACCEPTANCE VERIFICATION — executable evidence only.
Temporary test data only. Run with:
  python manage.py test ai_agents.tests.test_audit_acceptance_verification --keepdb -v2
"""
from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import MagicMock, patch

from django.contrib.contenttypes.models import ContentType
from django.db import IntegrityError, transaction
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from ai_agents.models import AuditScanRecord, Badge
from ai_agents.services import badge_rules
from ai_agents.services.audit_actions import forward_to_user, resolve_zero_time_enter
from ai_agents.services.audit_rules import (
    AuditRulesEngine,
    _get_data_owner,
    _resolve_audit_owner,
    get_all_domains,
    get_audit_options_for_rule,
    get_domain_rules,
)
from ai_agents.tasks import (
    check_audit_escalations_task,
    detect_audit_patterns_task,
    run_audit_scan_task,
    _send_audit_slack_notification,
)
from project.constants import TaskStatusChoices
from project.models.project import Project
from project.models.task import Task
from purchase_order.models.order import Order as PO
from purchase_order.models.vendor import Vendor
from user.constants import UserRoleChoices
from user.models import User

_COUNTER = 0


def _uid():
    global _COUNTER
    _COUNTER += 1
    return _COUNTER


def _user(name, role, email=None):
    uid = _uid()
    return User.objects.create_user(
        email=email or f"av_{name.lower()}{uid}@lfb-acceptance.test",
        username=f"av_{name.lower()}{uid}",
        name=name,
        password="testpass",
        role=role,
    )


def _project(owner, name="AV Project", status="pending"):
    return Project.objects.create(
        name=name,
        status=status,
        created_by=owner,
        start_date=date.today() - timedelta(days=30),
        est_end_date=date.today() + timedelta(days=60),
    )


def _task(project, assignee, name="AV Task", status=TaskStatusChoices.COMPLETED):
    t = Task.objects.create(
        project=project,
        assignee=assignee,
        name=name,
        status=status,
    )
    if status == TaskStatusChoices.COMPLETED:
        t.timer_elapsed = timedelta(0)
        t.save(update_fields=["timer_elapsed"])
    return t


def _audit_badge(**kwargs):
    defaults = {
        "badge_type": "warning",
        "rule_key": "audit_zero_time_completed",
        "description": "AV acceptance badge",
    }
    defaults.update(kwargs)
    badge = Badge(**defaults)
    badge.save()
    if badge.owner_id:
        badge.routed_to.set([badge.owner])
    return badge


BOSE_EMAIL = "bose_av@lfb-acceptance.test"
ANDY_EMAIL = "andy_av@lfb-acceptance.test"
JANA_EMAIL = "jana_av@lfb-acceptance.test"
JACQ_EMAIL = "jacq_av@lfb-acceptance.test"
MICHAEL_EMAIL = "michael_av@lfb-acceptance.test"
SOPHIA_EMAIL = "sophia_av@lfb-acceptance.test"


@override_settings(
    AUDIT_TRIAGE_USER_EMAIL=BOSE_EMAIL,
    AUDIT_ESCALATION_USER_EMAIL=ANDY_EMAIL,
    AUDIT_INVOICE_USER_EMAIL=JACQ_EMAIL,
    AUDIT_PO_USER_EMAIL=JANA_EMAIL,
    AUDIT_VENDOR_USER_EMAIL=JANA_EMAIL,
    AUDIT_PROJECT_USER_EMAIL=ANDY_EMAIL,
    AUDIT_CLIENT_USER_EMAIL=MICHAEL_EMAIL,
    AUDIT_FORMER_EMPLOYEE_EMAILS=[SOPHIA_EMAIL],
    AUDIT_PATTERN_THRESHOLD=10,
    AUDIT_PATTERN_DAYS=7,
)
class AcceptanceBase(TestCase):
    def setUp(self):
        self.bose = _user("Bose", UserRoleChoices.ADMIN, BOSE_EMAIL)
        self.andy = _user("Andy", UserRoleChoices.OWNER, ANDY_EMAIL)
        self.jana = _user("Jana", UserRoleChoices.PRODUCTION_LEAD, JANA_EMAIL)
        self.jacq = _user("Jacqueline", UserRoleChoices.ADMIN, JACQ_EMAIL)
        self.michael = _user("Michael", UserRoleChoices.OWNER, MICHAEL_EMAIL)
        self.sophia = _user("Sophia", UserRoleChoices.JR_DESIGNER, SOPHIA_EMAIL)
        self.assignee = _user("Assignee", UserRoleChoices.JR_DESIGNER)
        self.client_api = APIClient()


class TestInboxClarification(AcceptanceBase):
    """CLIENT REQ #1: audit badges appear in Badge Inbox (/badges/)."""

    def test_audit_badge_appears_in_owner_inbox(self):
        ct = ContentType.objects.get_for_model(Task)
        project = _project(self.andy)
        task = _task(project, self.assignee)
        badge = _audit_badge(
            owner=self.assignee,
            content_type=ct,
            object_id=task.pk,
            description="AV inbox check",
        )
        self.client_api.force_authenticate(user=self.assignee)
        resp = self.client_api.get("/api/v1/ai-agents/badges/?resolved=false&page_size=100")
        self.assertEqual(resp.status_code, 200, resp.content)
        ids = [b["id"] for b in resp.data.get("results", resp.data.get("badges", []))]
        # StandardPagination uses results
        if not ids and "results" not in (resp.data or {}):
            # Some wrappers nest under data
            payload = resp.json() if hasattr(resp, "json") else resp.data
            results = payload.get("results") or payload.get("data", {}).get("results") or []
            ids = [b["id"] for b in results]
        self.assertIn(badge.id, ids, f"Audit badge {badge.id} missing from inbox. payload={resp.data}")

    def test_unrelated_user_does_not_see_others_audit_badge_in_inbox_non_manager(self):
        ct = ContentType.objects.get_for_model(Task)
        project = _project(self.andy)
        task = _task(project, self.assignee)
        badge = _audit_badge(
            owner=self.assignee,
            content_type=ct,
            object_id=task.pk,
        )
        # Jana is PRODUCTION_LEAD — not in the manager role list for BadgeViewSet
        self.client_api.force_authenticate(user=self.jana)
        resp = self.client_api.get("/api/v1/ai-agents/badges/?resolved=false&page_size=100")
        self.assertEqual(resp.status_code, 200)
        results = resp.data.get("results") or []
        ids = [b["id"] for b in results]
        self.assertNotIn(badge.id, ids, "Jana (non-owner) must not see assignee's audit badge in inbox")


class TestIdenticalBadgesClarification(AcceptanceBase):
    """CLIENT REQ #2: users must only see badges relevant to them.

    Reproduce Jana/Jacqueline/Andy seeing identical badges.
    """

    def test_role_based_routing_creates_distinct_owners(self):
        rule_invoice = {"rule_key": "audit_invoice_no_project", "ambiguous": False}
        rule_po = {"rule_key": "audit_po_amount_zero", "ambiguous": False}
        from billing.models import Bill

        client_user = _user("BillClient", UserRoleChoices.CLIENT)
        bill = Bill.objects.create(client=client_user, status="draft")
        vendor = Vendor.objects.create(name=f"AV Vendor {_uid()}")
        po = PO.objects.create(vendor=vendor, status="pending", order_date=date.today())

        inv_owner = _resolve_audit_owner(rule_invoice, bill)
        po_owner = _resolve_audit_owner(rule_po, po)
        self.assertEqual(inv_owner.email, JACQ_EMAIL)
        self.assertEqual(po_owner.email, JANA_EMAIL)
        self.assertNotEqual(inv_owner.id, po_owner.id)

    def test_manager_roles_only_see_relevant_badges_in_inbox(self):
        ct = ContentType.objects.get_for_model(Task)
        project = _project(self.andy)
        task = _task(project, self.assignee)
        badge_a = _audit_badge(
            owner=self.assignee,
            content_type=ct,
            object_id=task.pk,
            rule_key="audit_zero_time_completed",
            description="AV assignee badge",
        )
        badge_b = _audit_badge(
            owner=self.jana,
            content_type=ct,
            object_id=task.pk,
            rule_key="audit_vague_task_name",
            description="AV jana badge",
        )
        badge_c = _audit_badge(
            owner=self.andy,
            content_type=ct,
            object_id=task.pk,
            rule_key="audit_stale_in_progress",
            description="AV andy badge",
        )
        badge_d = _audit_badge(
            owner=self.jacq,
            content_type=ct,
            object_id=task.pk,
            rule_key="audit_completed_open_subtasks",
            description="AV jacqueline badge",
        )

        def inbox_ids(user):
            self.client_api.force_authenticate(user=user)
            resp = self.client_api.get("/api/v1/ai-agents/badges/?resolved=false&page_size=100")
            self.assertEqual(resp.status_code, 200)
            return sorted(b["id"] for b in (resp.data.get("results") or []))

        andy_ids = inbox_ids(self.andy)  # OWNER → manager → all
        jacq_ids = inbox_ids(self.jacq)  # ADMIN → manager → all
        jana_ids = inbox_ids(self.jana)  # PRODUCTION_LEAD → scoped
        assignee_ids = inbox_ids(self.assignee)

        self.assertNotEqual(andy_ids, jacq_ids)
        self.assertNotIn(badge_a.id, andy_ids)
        self.assertNotIn(badge_b.id, andy_ids)
        self.assertIn(badge_c.id, andy_ids)
        self.assertNotIn(badge_d.id, andy_ids)
        self.assertNotIn(badge_a.id, jacq_ids)
        self.assertNotIn(badge_b.id, jacq_ids)
        self.assertNotIn(badge_c.id, jacq_ids)
        self.assertIn(badge_d.id, jacq_ids)
        self.assertIn(badge_a.id, assignee_ids)
        self.assertNotIn(badge_b.id, assignee_ids)
        self.assertIn(badge_b.id, jana_ids)
        self.assertNotIn(badge_a.id, jana_ids)

    def test_audit_badges_endpoint_scopes_non_triage_user(self):
        ct = ContentType.objects.get_for_model(Task)
        project = _project(self.andy)
        task = _task(project, self.assignee)
        _audit_badge(owner=self.assignee, content_type=ct, object_id=task.pk)
        self.client_api.force_authenticate(user=self.jana)
        resp = self.client_api.get("/api/v1/ai-agents/audit/badges/?status=open")
        self.assertEqual(resp.status_code, 403)


class TestAuditBadgeListPagination(AcceptanceBase):
    """GET /audit/badges/ — standard DRF pagination, filters, priority ordering."""

    URL = "/api/v1/ai-agents/audit/badges/"

    def _make_task_badges(self, count, owner=None, rule_key="audit_zero_time_completed", **kwargs):
        ct = ContentType.objects.get_for_model(Task)
        project = _project(self.andy)
        owner = owner or self.assignee
        badges = []
        for i in range(count):
            task = _task(project, owner, name=f"AV Pag Task {_uid()}")
            badges.append(
                _audit_badge(
                    owner=owner,
                    content_type=ct,
                    object_id=task.pk,
                    rule_key=rule_key,
                    **kwargs,
                )
            )
        return badges

    def test_paginated_response_shape_page_one(self):
        self._make_task_badges(3)
        self.client_api.force_authenticate(user=self.bose)
        resp = self.client_api.get(f"{self.URL}?status=open&page_size=2")
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual(
            set(resp.data.keys()),
            {"count", "next", "previous", "results"},
        )
        self.assertEqual(resp.data["count"], 3)
        self.assertEqual(len(resp.data["results"]), 2)
        self.assertIsNone(resp.data["previous"])
        self.assertIsNotNone(resp.data["next"])

    def test_page_two_returns_remaining_results(self):
        badges = self._make_task_badges(3)
        self.client_api.force_authenticate(user=self.bose)
        resp1 = self.client_api.get(f"{self.URL}?status=open&page_size=2&page=1")
        resp2 = self.client_api.get(f"{self.URL}?status=open&page_size=2&page=2")
        self.assertEqual(resp1.status_code, 200)
        self.assertEqual(resp2.status_code, 200)
        ids1 = {b["id"] for b in resp1.data["results"]}
        ids2 = {b["id"] for b in resp2.data["results"]}
        self.assertEqual(len(ids1), 2)
        self.assertEqual(len(ids2), 1)
        self.assertEqual(ids1 | ids2, {b.id for b in badges})
        self.assertFalse(ids1 & ids2)

    def test_page_size_limits_results(self):
        self._make_task_badges(5)
        self.client_api.force_authenticate(user=self.bose)
        resp = self.client_api.get(f"{self.URL}?status=open&page_size=3")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data["count"], 5)
        self.assertEqual(len(resp.data["results"]), 3)

    def test_status_filter_open_and_resolved(self):
        ct = ContentType.objects.get_for_model(Task)
        project = _project(self.andy)
        open_task = _task(project, self.assignee, name="Open AV")
        resolved_task = _task(project, self.assignee, name="Resolved AV")
        open_badge = _audit_badge(
            owner=self.assignee, content_type=ct, object_id=open_task.pk,
        )
        resolved_badge = _audit_badge(
            owner=self.assignee, content_type=ct, object_id=resolved_task.pk,
        )
        resolved_badge.resolved_at = timezone.now()
        resolved_badge.save(update_fields=["resolved_at"])

        self.client_api.force_authenticate(user=self.bose)
        open_resp = self.client_api.get(f"{self.URL}?status=open&paginate=false")
        resolved_resp = self.client_api.get(f"{self.URL}?status=resolved&paginate=false")
        open_ids = {b["id"] for b in open_resp.data["results"]}
        resolved_ids = {b["id"] for b in resolved_resp.data["results"]}
        self.assertIn(open_badge.id, open_ids)
        self.assertNotIn(resolved_badge.id, open_ids)
        self.assertIn(resolved_badge.id, resolved_ids)
        self.assertNotIn(open_badge.id, resolved_ids)

    def test_owner_id_filter(self):
        ct = ContentType.objects.get_for_model(Task)
        project = _project(self.andy)
        task_a = _task(project, self.assignee, name="Owner A")
        task_b = _task(project, self.jana, name="Owner B")
        badge_a = _audit_badge(
            owner=self.assignee, content_type=ct, object_id=task_a.pk,
        )
        badge_b = _audit_badge(
            owner=self.jana, content_type=ct, object_id=task_b.pk,
        )
        self.client_api.force_authenticate(user=self.bose)
        resp = self.client_api.get(
            f"{self.URL}?status=open&owner_id={self.assignee.id}&paginate=false",
        )
        self.assertEqual(resp.status_code, 200)
        ids = {b["id"] for b in resp.data["results"]}
        self.assertIn(badge_a.id, ids)
        self.assertNotIn(badge_b.id, ids)

    def test_owner_id_invalid_returns_400(self):
        self.client_api.force_authenticate(user=self.bose)
        resp = self.client_api.get(f"{self.URL}?owner_id=not-an-int")
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.data["error"], "owner_id must be an integer")

    def test_domain_filter(self):
        ct_task = ContentType.objects.get_for_model(Task)
        ct_project = ContentType.objects.get_for_model(Project)
        project = _project(self.andy)
        task = _task(project, self.assignee, name="Domain task")
        task_badge = _audit_badge(
            owner=self.assignee,
            content_type=ct_task,
            object_id=task.pk,
            rule_key="audit_zero_time_completed",
        )
        project_badge = _audit_badge(
            owner=self.assignee,
            content_type=ct_project,
            object_id=project.pk,
            rule_key="audit_stale_project",
        )
        self.client_api.force_authenticate(user=self.bose)
        resp = self.client_api.get(
            f"{self.URL}?status=open&domain=projects&paginate=false",
        )
        self.assertEqual(resp.status_code, 200)
        ids = {b["id"] for b in resp.data["results"]}
        self.assertIn(project_badge.id, ids)
        self.assertNotIn(task_badge.id, ids)

    def test_priority_ordering_preserved_across_pages(self):
        ct = ContentType.objects.get_for_model(Task)
        active_project = _project(self.andy, name="Active AV", status="pending")
        archived_project = _project(self.andy, name="Archived AV", status="archived")
        task_active = _task(active_project, self.assignee, name="Active task")
        task_archived = _task(archived_project, self.assignee, name="Archived task")
        badge_active = _audit_badge(
            owner=self.assignee,
            content_type=ct,
            object_id=task_active.pk,
            rule_key="audit_stale_project",
        )
        badge_archived = _audit_badge(
            owner=self.assignee,
            content_type=ct,
            object_id=task_archived.pk,
            rule_key="audit_stale_project",
        )
        self.client_api.force_authenticate(user=self.bose)
        page1 = self.client_api.get(f"{self.URL}?status=open&page_size=1&page=1")
        page2 = self.client_api.get(f"{self.URL}?status=open&page_size=1&page=2")
        self.assertEqual(page1.data["results"][0]["id"], badge_active.id)
        self.assertEqual(page2.data["results"][0]["id"], badge_archived.id)

    def test_serializer_output_fields(self):
        ct = ContentType.objects.get_for_model(Task)
        project = _project(self.andy)
        task = _task(project, self.assignee)
        badge = _audit_badge(
            owner=self.assignee, content_type=ct, object_id=task.pk,
        )
        self.client_api.force_authenticate(user=self.bose)
        resp = self.client_api.get(f"{self.URL}?status=open&paginate=false")
        item = next(b for b in resp.data["results"] if b["id"] == badge.id)
        self.assertEqual(
            set(item.keys()),
            {
                "id",
                "badge_type",
                "rule_key",
                "description",
                "owner_id",
                "owner_name",
                "routed_to",
                "resolved",
                "resolved_at",
                "escalated",
                "escalated_to",
                "resolution_data",
                "hours_open",
                "created_at",
                "content_type",
                "object_id",
            },
        )


class TestDashboardAPIs(AcceptanceBase):
    def test_unauthenticated_gets_401(self):
        resp = self.client_api.get("/api/v1/ai-agents/audit/domains/summary/")
        self.assertEqual(resp.status_code, 401)

    def test_domain_summary_shape_and_db_crosscheck(self):
        self.client_api.force_authenticate(user=self.bose)
        engine = AuditRulesEngine()
        project = _project(self.andy)
        _task(project, self.assignee)
        engine.run_domain_scan("tasks_and_time", incremental=False)

        resp = self.client_api.get("/api/v1/ai-agents/audit/domains/summary/")
        self.assertEqual(resp.status_code, 200)
        domains = {d["domain"]: d for d in resp.data["domains"]}
        self.assertEqual(set(domains), set(get_all_domains()))
        for key in (
            "last_scan_at",
            "last_scan_status",
            "issues_found_last_scan",
            "issues_resolved_cumulative",
            "issues_outstanding",
            "issues_forwarded",
        ):
            self.assertIn(key, domains["tasks_and_time"])

        # DB cross-check outstanding for tasks_and_time
        from ai_agents.views import AuditDomainSummaryView

        view = AuditDomainSummaryView()
        db_outstanding = view._count_domain_badges("tasks_and_time", resolved=False)
        self.assertEqual(domains["tasks_and_time"]["issues_outstanding"], db_outstanding)

    def test_forwarded_count_counts_forward_action(self):
        ct = ContentType.objects.get_for_model(Task)
        project = _project(self.andy)
        task = _task(project, self.assignee)
        badge = _audit_badge(owner=self.assignee, content_type=ct, object_id=task.pk)
        forward_to_user(badge, {"user_id": self.jana.id})
        badge.refresh_from_db()
        self.assertEqual((badge.resolution_data or {}).get("action"), "forwarded")
        self.assertFalse(badge.escalated)

        from ai_agents.views import AuditDomainSummaryView

        view = AuditDomainSummaryView()
        forwarded = view._count_domain_badges("tasks_and_time", resolved=False, forwarded_only=True)
        self.assertEqual(
            forwarded,
            1,
            "Forwarded counter must count open badges whose action is forwarded",
        )

    def test_orphan_invoice_included_in_invoice_domain_counts(self):
        from django.db.models import Q
        from billing.models import Bill

        client_user = _user("OrphanClient", UserRoleChoices.CLIENT)
        bill = Bill.objects.create(client=client_user, status="draft")
        ct = ContentType.objects.get_for_model(Bill)
        badge = _audit_badge(
            owner=self.jacq,
            content_type=ct,
            object_id=bill.pk,
            rule_key="audit_orphan_invoice",
            description="AV orphan",
        )
        from ai_agents.views import AuditDomainSummaryView

        view = AuditDomainSummaryView()
        fragment = view._domain_to_rule_fragment("invoices_and_billing")
        self.assertIn("audit_orphan_invoice", fragment)
        qs = Badge.objects.filter(
            rule_key__startswith="audit_", resolved_at__isnull=True, id=badge.id
        )
        q_filters = Q()
        for kw in fragment.split("|"):
            q_filters |= Q(rule_key__startswith=kw)
        self.assertTrue(qs.filter(q_filters).exists())

    def test_burndown_series_and_invalid_dates(self):
        self.client_api.force_authenticate(user=self.andy)
        resp = self.client_api.get(
            "/api/v1/ai-agents/audit/burndown/?from=2026-06-01&to=2026-07-03"
        )
        self.assertEqual(resp.status_code, 200)
        series = resp.data["series"]
        self.assertTrue(len(series) > 0)
        self.assertEqual(set(series[0]), {"date", "found", "resolved", "outstanding"})

        bad = self.client_api.get("/api/v1/ai-agents/audit/burndown/?from=not-a-date&to=2026-07-03")
        self.assertEqual(bad.status_code, 400)

    def test_priority_sorts_oldest_first_within_same_tier(self):
        from ai_agents.views import _audit_badge_priority_sort_key

        ct = ContentType.objects.get_for_model(Task)
        project = _project(self.andy)
        old_task = _task(project, self.assignee, name="old priority")
        new_task = _task(project, self.assignee, name="new priority")
        old_badge = _audit_badge(
            owner=self.assignee,
            content_type=ct,
            object_id=old_task.pk,
            rule_key="audit_vague_task_name",
        )
        new_badge = _audit_badge(
            owner=self.assignee,
            content_type=ct,
            object_id=new_task.pk,
            rule_key="audit_vague_task_name",
        )
        Badge.objects.filter(pk=old_badge.pk).update(
            created_at=timezone.now() - timedelta(days=10)
        )
        old_badge.refresh_from_db()
        self.assertLess(
            _audit_badge_priority_sort_key(old_badge),
            _audit_badge_priority_sort_key(new_badge),
        )

    def test_andy_dashboard_is_read_only(self):
        self.client_api.force_authenticate(user=self.andy)
        with patch("ai_agents.tasks.run_audit_scan_task.delay") as delay:
            delay.return_value = MagicMock(id="fake-celery-id")
            resp = self.client_api.post(
                "/api/v1/ai-agents/audit/domains/vendors/scan/",
                {"domain": "vendors", "incremental": True},
                format="json",
            )
        self.assertEqual(resp.status_code, 403)
        self.assertFalse(delay.called)

    def test_bose_can_trigger_scan(self):
        self.client_api.force_authenticate(user=self.bose)
        with patch("ai_agents.tasks.run_audit_scan_task.delay") as delay:
            delay.return_value = MagicMock(id="fake-celery-id")
            resp = self.client_api.post(
                "/api/v1/ai-agents/audit/domains/vendors/scan/",
                {"domain": "vendors", "incremental": True},
                format="json",
            )
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual(resp.data["status"], "started")
        self.assertTrue(delay.called)

    def test_progress_includes_eta_field(self):
        self.client_api.force_authenticate(user=self.bose)
        record = AuditScanRecord.objects.create(
            domain="tasks_and_time",
            status="running",
            started_at=timezone.now(),
            total_objects_evaluated=100,
            current_progress=25,
        )
        resp = self.client_api.get(f"/api/v1/ai-agents/audit/scans/{record.pk}/progress/")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data["percentage"], 25.0)
        self.assertIn("estimated_time_remaining", resp.data)
        self.assertIsInstance(resp.data["estimated_time_remaining"], int)


class TestScanDedupConcurrency(AcceptanceBase):
    def test_repeated_scan_no_duplicate_open_badges(self):
        project = _project(self.andy)
        task = _task(project, self.assignee)
        engine = AuditRulesEngine()
        r1 = engine.run_domain_scan("tasks_and_time", incremental=False)
        r2 = engine.run_domain_scan("tasks_and_time", incremental=False)
        ct = ContentType.objects.get_for_model(Task)
        open_count = Badge.objects.filter(
            content_type=ct,
            object_id=task.pk,
            rule_key="audit_zero_time_completed",
            resolved_at__isnull=True,
        ).count()
        self.assertEqual(open_count, 1, f"Expected 1 open badge after 2 scans; got {open_count}. r1={r1} r2={r2}")

    def test_concurrent_evaluate_does_not_create_duplicates(self):
        """Repeated overlapping evaluations preserve one open badge."""
        project = _project(self.andy)
        task = _task(project, self.assignee)
        ct = ContentType.objects.get_for_model(Task)
        rule = {
            "rule_key": "audit_zero_time_completed",
            "check": lambda o: True,
            "badge_type": "warning",
            "description": lambda o: "concurrent",
            "ambiguous": False,
            "options": [],
        }
        engine = AuditRulesEngine()
        engine._evaluate_object(task, [rule])
        engine._evaluate_object(task, [rule])
        count = Badge.objects.filter(
            content_type=ct,
            object_id=task.pk,
            rule_key="audit_zero_time_completed",
            resolved_at__isnull=True,
        ).count()
        self.assertEqual(count, 1, f"Overlapping evaluate produced {count} badges")

    def test_double_resolution_rejected(self):
        project = _project(self.andy)
        task = _task(project, self.assignee)
        ct = ContentType.objects.get_for_model(Task)
        badge = _audit_badge(owner=self.assignee, content_type=ct, object_id=task.pk)
        self.client_api.force_authenticate(user=self.assignee)
        r1 = self.client_api.post(
            f"/api/v1/ai-agents/badges/{badge.id}/apply-option/",
            {"option_key": "confirm_zero", "args": {}},
            format="json",
        )
        self.assertIn(r1.status_code, (200, 201), r1.content)
        r2 = self.client_api.post(
            f"/api/v1/ai-agents/badges/{badge.id}/apply-option/",
            {"option_key": "confirm_zero", "args": {}},
            format="json",
        )
        self.assertEqual(r2.status_code, 400, r2.content)
        self.assertIn("already resolved", str(r2.data).lower() + str(r2.content).lower())

    def test_database_rejects_duplicate_open_badge(self):
        project = _project(self.andy)
        task = _task(project, self.assignee)
        ct = ContentType.objects.get_for_model(Task)
        _audit_badge(owner=self.assignee, content_type=ct, object_id=task.pk)

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Badge.objects.bulk_create(
                    [
                        Badge(
                            badge_type="warning",
                            rule_key="audit_zero_time_completed",
                            description="database duplicate",
                            owner=self.assignee,
                            content_type=ct,
                            object_id=task.pk,
                        ),
                    ]
                )


class TestNoDismiss(AcceptanceBase):
    def test_audit_options_have_no_dismiss_key(self):
        forbidden = {"dismiss", "close", "ignore", "snooze"}
        for domain in get_all_domains():
            from ai_agents.services.audit_rules import get_domain_rules

            for rule in get_domain_rules(domain):
                for opt in rule.get("options", []):
                    self.assertNotIn(opt["key"].lower(), forbidden, rule["rule_key"])

    def test_manual_resolve_endpoint_rejects_audit_badge(self):
        project = _project(self.andy)
        task = _task(project, self.assignee)
        ct = ContentType.objects.get_for_model(Task)
        badge = _audit_badge(owner=self.assignee, content_type=ct, object_id=task.pk)
        self.client_api.force_authenticate(user=self.assignee)
        resp = self.client_api.post(
            f"/api/v1/ai-agents/badges/{badge.id}/resolve/",
            {"resolution_note": "AV manual resolve bypass"},
            format="json",
        )
        self.assertEqual(resp.status_code, 400, resp.content)
        badge.refresh_from_db()
        self.assertFalse(badge.is_resolved)


class TestRoutingMatrix(AcceptanceBase):
    def test_task_routes_to_assignee(self):
        project = _project(self.andy)
        task = _task(project, self.assignee)
        owner = _get_data_owner("audit_zero_time_completed", task)
        self.assertEqual(owner.id, self.assignee.id)

    def test_former_employee_routes_to_bose(self):
        project = _project(self.andy)
        task = _task(project, self.sophia)
        owner = _resolve_audit_owner(
            {"rule_key": "audit_zero_time_completed", "ambiguous": False}, task
        )
        self.assertEqual(owner.email, BOSE_EMAIL)

    def test_ambiguous_routes_to_bose(self):
        project = _project(self.andy)
        task = _task(project, self.assignee)
        owner = _resolve_audit_owner(
            {"rule_key": "audit_duplicate_task", "ambiguous": True}, task
        )
        self.assertEqual(owner.email, BOSE_EMAIL)

    def test_unassigned_task_routes_to_bose(self):
        project = _project(self.andy)
        task = Task.objects.create(
            project=project,
            assignee=None,
            name="Unassigned AV",
            status=TaskStatusChoices.COMPLETED,
        )
        owner = _resolve_audit_owner(
            {"rule_key": "audit_zero_time_completed", "ambiguous": False}, task
        )
        self.assertEqual(owner.email, BOSE_EMAIL)

    def test_domain_roles(self):
        from billing.models import Bill

        client_user = _user("DomClient", UserRoleChoices.CLIENT)
        bill = Bill.objects.create(client=client_user, status="draft")
        vendor = Vendor.objects.create(name=f"AVV {_uid()}")
        po = PO.objects.create(vendor=vendor, status="pending", order_date=date.today())
        project = _project(self.andy, name="No billing")

        self.assertEqual(_get_data_owner("audit_invoice_no_project", bill).email, JACQ_EMAIL)
        self.assertEqual(_get_data_owner("audit_po_stale_pending", po).email, JANA_EMAIL)
        self.assertEqual(_get_data_owner("audit_vendor_no_contact", vendor).email, JANA_EMAIL)
        self.assertEqual(
            _get_data_owner("audit_missing_billing_type", project).email, ANDY_EMAIL
        )
        self.assertEqual(
            _get_data_owner("audit_client_missing_email", client_user).email, MICHAEL_EMAIL
        )

    def test_ownerless_stale_project_falls_back_to_andy(self):
        project = MagicMock(created_by=None)
        project.tasks.select_related.return_value.first.return_value = None
        self.assertEqual(
            _get_data_owner("audit_stale_project", project).email,
            ANDY_EMAIL,
        )


class TestEscalationAndPattern(AcceptanceBase):
    def test_day10_and_day20(self):
        ct = ContentType.objects.get_for_model(Task)
        project = _project(self.andy)
        task = _task(project, self.assignee)
        badge = _audit_badge(owner=self.assignee, content_type=ct, object_id=task.pk)
        Badge.objects.filter(pk=badge.pk).update(
            created_at=timezone.now() - timedelta(hours=241)
        )
        out = check_audit_escalations_task()
        self.assertGreaterEqual(out["escalated_day10"], 1)
        badge.refresh_from_db()
        self.assertTrue(badge.escalated)
        self.assertEqual(badge.escalated_to_id, self.bose.id)

        Badge.objects.filter(pk=badge.pk).update(
            escalated_at=timezone.now() - timedelta(hours=241),
            created_at=timezone.now() - timedelta(hours=481),
            resolution_data={"escalation_round": 1, "escalated_at_day": 10},
        )
        out2 = check_audit_escalations_task()
        self.assertGreaterEqual(out2["escalated_day20"], 1)
        badge.refresh_from_db()
        self.assertTrue((badge.resolution_data or {}).get("needs_bose_decision"))

    def test_pattern_detection(self):
        ct = ContentType.objects.get_for_model(Task)
        project = _project(self.andy)
        for i in range(10):
            task = _task(project, self.assignee, name=f"AV pattern {i}")
            b = _audit_badge(
                owner=self.assignee,
                content_type=ct,
                object_id=task.pk,
                description=f"pattern {i}",
            )
            Badge.objects.filter(pk=b.pk).update(
                created_at=timezone.now() - timedelta(days=10)
            )
        result = detect_audit_patterns_task()
        self.assertGreaterEqual(result.get("patterns_created", result.get("patterns_found", 0)), 1)
        self.assertTrue(
            Badge.objects.filter(
                rule_key="audit_pattern_stagnation",
                owner=self.bose,
                resolved_at__isnull=True,
            ).exists()
        )

    def test_pattern_escalate_to_andy_routes_and_keeps_open(self):
        from ai_agents.services.audit_actions import pattern_escalate_to_andy

        ct = ContentType.objects.get_for_model(User)
        badge = _audit_badge(
            owner=self.bose,
            content_type=ct,
            object_id=self.assignee.pk,
            rule_key="audit_pattern_stagnation",
        )
        result = pattern_escalate_to_andy(badge, {})
        badge.refresh_from_db()
        self.assertEqual((badge.resolution_data or {}).get("action"), "pattern_escalated_to_andy")
        self.assertEqual(badge.escalated_to_id, self.andy.id)
        self.assertTrue(badge.escalated)
        self.assertTrue(result["_keep_badge_open"])

    def test_pattern_and_day20_options_apply_end_to_end(self):
        ct = ContentType.objects.get_for_model(User)
        pattern = _audit_badge(
            owner=self.bose,
            content_type=ct,
            object_id=self.assignee.pk,
            rule_key="audit_pattern_stagnation",
        )
        day20 = _audit_badge(
            owner=self.bose,
            content_type=ct,
            object_id=self.assignee.pk,
            rule_key="audit_zero_time_completed",
            resolution_data={"needs_bose_decision": True, "escalation_round": 2},
        )
        self.client_api.force_authenticate(user=self.bose)

        pattern_response = self.client_api.post(
            f"/api/v1/ai-agents/badges/{pattern.pk}/apply_option/",
            {"option_key": "pattern_escalate_to_andy", "args": {}},
            format="json",
        )
        day20_response = self.client_api.post(
            f"/api/v1/ai-agents/badges/{day20.pk}/apply_option/",
            {"option_key": "day20_fix_myself", "args": {}},
            format="json",
        )

        self.assertEqual(pattern_response.status_code, 200, pattern_response.content)
        self.assertEqual(day20_response.status_code, 200, day20_response.content)
        pattern.refresh_from_db()
        day20.refresh_from_db()
        self.assertFalse(pattern.is_resolved)
        self.assertEqual(pattern.escalated_to_id, self.andy.id)
        self.assertFalse(day20.is_resolved)
        self.assertNotIn(
            "day20_fix_myself",
            {
                option["key"]
                for option in badge_rules.get_options_for_rule(
                    day20.rule_key, badge=day20
                )
            },
        )


class TestResolutionDataMutation(AcceptanceBase):
    def test_duplicate_pair_options_apply_end_to_end(self):
        rule = next(
            rule
            for rule in get_domain_rules("tasks_and_time")
            if rule["rule_key"] == "audit_duplicate_task"
        )
        project = _project(self.andy)
        start = timezone.now()

        def make_pair(base_name):
            first = Task.objects.create(
                project=project,
                assignee=self.assignee,
                name=base_name,
                status=TaskStatusChoices.PENDING,
                start_at=start,
                due_at=start + timedelta(days=2),
            )
            second = Task.objects.create(
                project=project,
                assignee=self.assignee,
                name=f"{base_name} revised",
                status=TaskStatusChoices.PENDING,
                start_at=start + timedelta(days=1),
                due_at=start + timedelta(days=3),
            )
            return first, second

        first_a, second_a = make_pair("Homepage banner mockup")
        first_b, second_b = make_pair("Annual financial report")
        engine = AuditRulesEngine()
        self.assertEqual(engine._evaluate_object(first_a, [rule])[0], 1)
        self.assertEqual(engine._evaluate_object(first_b, [rule])[0], 1)
        badges = list(
            Badge.objects.filter(
                rule_key="audit_duplicate_task",
                object_id__in=[first_a.pk, first_b.pk],
            ).order_by("object_id")
        )
        self.assertEqual(len(badges), 2)
        self.assertEqual(badges[0].resolution_data["duplicate_task_id"], second_a.pk)
        self.assertEqual(badges[1].resolution_data["duplicate_task_id"], second_b.pk)
        self.assertEqual(
            {option["key"] for option in badge_rules.get_options_for_rule(
                "audit_duplicate_task", badge=badges[0]
            )},
            {"keep_a", "keep_b", "not_duplicates"},
        )

        self.client_api.force_authenticate(user=self.bose)
        keep_current = self.client_api.post(
            f"/api/v1/ai-agents/badges/{badges[0].pk}/apply_option/",
            {"option_key": "keep_a", "args": {}},
            format="json",
        )
        keep_other = self.client_api.post(
            f"/api/v1/ai-agents/badges/{badges[1].pk}/apply_option/",
            {"option_key": "keep_b", "args": {}},
            format="json",
        )
        self.assertEqual(keep_current.status_code, 200, keep_current.content)
        self.assertEqual(keep_other.status_code, 200, keep_other.content)
        first_a.refresh_from_db()
        second_a.refresh_from_db()
        first_b.refresh_from_db()
        second_b.refresh_from_db()
        self.assertNotEqual(first_a.status, TaskStatusChoices.ARCHIVED)
        self.assertEqual(second_a.status, TaskStatusChoices.ARCHIVED)
        self.assertEqual(first_b.status, TaskStatusChoices.ARCHIVED)
        self.assertNotEqual(second_b.status, TaskStatusChoices.ARCHIVED)

    def test_invoice_mismatch_options_are_status_specific(self):
        from billing.constants import BillStatusChoices
        from billing.models import Bill

        client_user = _user("MismatchClient", UserRoleChoices.CLIENT)
        sent = Bill.objects.create(
            client=client_user,
            status=BillStatusChoices.SENT,
            sent_at=None,
        )
        paid = Bill.objects.create(
            client=client_user,
            status=BillStatusChoices.PAID,
            paid_at=None,
        )
        ct = ContentType.objects.get_for_model(Bill)
        sent_badge = _audit_badge(
            owner=self.bose,
            content_type=ct,
            object_id=sent.pk,
            rule_key="audit_invoice_status_mismatch",
        )
        paid_badge = _audit_badge(
            owner=self.bose,
            content_type=ct,
            object_id=paid.pk,
            rule_key="audit_invoice_status_mismatch",
        )
        sent_keys = {
            option["key"]
            for option in badge_rules.get_options_for_rule(
                sent_badge.rule_key, badge=sent_badge
            )
        }
        paid_keys = {
            option["key"]
            for option in badge_rules.get_options_for_rule(
                paid_badge.rule_key, badge=paid_badge
            )
        }
        self.assertEqual(sent_keys, {"set_sent_date", "revert_status"})
        self.assertEqual(paid_keys, {"set_paid_date", "revert_status"})

    def test_po_amount_without_line_item_stays_unfixed(self):
        from ai_agents.services import audit_actions

        po = PO.objects.create(
            vendor=Vendor.objects.create(name=f"No Items {_uid()}"),
            status="pending",
            order_date=date.today(),
        )
        badge = MagicMock(parent_object=po)
        with self.assertRaisesRegex(ValueError, "no line items"):
            audit_actions.resolve_set_po_amount(badge, {"amount": "100.00"})

    def test_zero_time_enter_updates_db(self):
        project = _project(self.andy)
        task = _task(project, self.assignee)
        ct = ContentType.objects.get_for_model(Task)
        badge = _audit_badge(owner=self.assignee, content_type=ct, object_id=task.pk)
        before = task.timer_elapsed
        resolve_zero_time_enter(badge, {"time_input": "1:10"})
        task.refresh_from_db()
        # 1:10 → ceiling to 1.25 hours
        self.assertNotEqual(before, task.timer_elapsed)
        hours = task.timer_elapsed.total_seconds() / 3600
        self.assertEqual(hours, 1.25)

    def test_verified_not_reflagged(self):
        project = _project(self.andy)
        task = _task(project, self.assignee)
        ct = ContentType.objects.get_for_model(Task)
        badge = _audit_badge(owner=self.assignee, content_type=ct, object_id=task.pk)
        badge.resolution_data = {"action": "data_is_correct"}
        badge.resolved_at = timezone.now()
        badge.save()
        engine = AuditRulesEngine()
        engine.run_domain_scan("tasks_and_time", incremental=False)
        open_count = Badge.objects.filter(
            content_type=ct,
            object_id=task.pk,
            rule_key="audit_zero_time_completed",
            resolved_at__isnull=True,
        ).count()
        self.assertEqual(open_count, 0)

    def test_remaining_project_mutations(self):
        from ai_agents.services import audit_actions
        from project.models.catalog import WorkType

        original_client = _user("OriginalClient", UserRoleChoices.CLIENT)
        replacement_client = _user("ReplacementClient", UserRoleChoices.CLIENT)
        project = _project(self.andy)
        project.client = original_client
        project.save(update_fields=["client", "updated_at"])
        work_type = WorkType.objects.create(
            name=f"Acceptance Work Type {_uid()}",
            category=WorkType.Category.DESIGN,
        )
        badge = MagicMock(parent_object=project)

        audit_actions.resolve_set_project_start_date(
            badge, {"date": "2026-01-15"}
        )
        audit_actions.resolve_set_project_end_date(
            badge, {"date": "2026-06-30"}
        )
        audit_actions.resolve_set_work_type(
            badge, {"work_type_id": work_type.pk}
        )
        audit_actions.resolve_reassign_client(
            badge, {"client_id": replacement_client.pk}
        )
        project.refresh_from_db()

        self.assertEqual(project.start_date, date(2026, 1, 15))
        self.assertEqual(project.est_end_date, date(2026, 6, 30))
        self.assertEqual(project.work_type_id, work_type.pk)
        self.assertEqual(project.client_id, replacement_client.pk)

    def test_remaining_invoice_mutations(self):
        from ai_agents.services import audit_actions
        from billing.constants import BillStatusChoices
        from billing.models import Bill

        client_user = _user("InvoiceClient", UserRoleChoices.CLIENT)
        project = _project(self.andy)
        bill = Bill.objects.create(
            client=client_user,
            status=BillStatusChoices.SENT,
        )
        badge = MagicMock(parent_object=bill)

        audit_actions.resolve_set_sent_at_now(badge, {})
        audit_actions.resolve_set_paid_at_now(badge, {})
        audit_actions.resolve_link_invoice_project(
            badge, {"project_id": project.pk}
        )
        bill.refresh_from_db()
        self.assertIsNotNone(bill.sent_at)
        self.assertIsNotNone(bill.paid_at)
        self.assertEqual(bill.project_id, project.pk)

        audit_actions.resolve_revert_invoice_status(badge, {})
        bill.refresh_from_db()
        self.assertEqual(bill.status, BillStatusChoices.DRAFT)

        bill.status = BillStatusChoices.PAID
        bill.save(update_fields=["status", "updated_at"])
        audit_actions.resolve_revert_invoice_status(badge, {})
        bill.refresh_from_db()
        self.assertEqual(bill.status, BillStatusChoices.SENT)

        audit_actions.resolve_write_off(badge, {})
        bill.refresh_from_db()
        self.assertEqual(bill.status, BillStatusChoices.CANCELLED)

    def test_remaining_po_and_vendor_mutations(self):
        from ai_agents.services import audit_actions
        from purchase_order.constants import OrderStatusChoices

        vendor = Vendor.objects.create(name=f"Mutation Vendor {_uid()}")
        po = PO.objects.create(
            vendor=vendor,
            status="pending",
            order_date=date.today(),
        )
        po_badge = MagicMock(parent_object=po)
        audit_actions.resolve_mark_po_received(po_badge, {})
        po.refresh_from_db()
        self.assertEqual(po.status, OrderStatusChoices.DELIVERED)

        first_item = MagicMock()
        po_with_item = MagicMock(pk=po.pk)
        po_with_item.items.first.return_value = first_item
        amount_badge = MagicMock(parent_object=po_with_item)
        audit_actions.resolve_set_po_amount(amount_badge, {"amount": "125.50"})
        self.assertEqual(first_item.unit_cost, Decimal("125.50"))
        first_item.save.assert_called_once_with(
            update_fields=["unit_cost", "updated_at"]
        )

        vendor_badge = MagicMock(parent_object=vendor)
        audit_actions.resolve_update_vendor_contact(
            vendor_badge,
            {"email": "vendor@acceptance.test", "phone": "555-0100"},
        )
        vendor.refresh_from_db()
        self.assertEqual(vendor.email, "vendor@acceptance.test")
        self.assertEqual(vendor.phone_number, "555-0100")

    def test_remaining_client_and_vertical_mutations(self):
        from ai_agents.services import audit_actions
        from client.models import ClientProfile

        client_user = _user("MutationClient", UserRoleChoices.CLIENT)
        target_client = _user("MergeTarget", UserRoleChoices.CLIENT)
        client_badge = MagicMock(parent_object=client_user)
        audit_actions.resolve_set_client_email(
            client_badge, {"email": "changed@acceptance.test"}
        )
        audit_actions.resolve_set_client_address(
            client_badge, {"address": "123 Acceptance Way"}
        )
        client_user.refresh_from_db()
        profile = ClientProfile.objects.get(user=client_user)
        self.assertEqual(client_user.email, "changed@acceptance.test")
        self.assertEqual(profile.address, "123 Acceptance Way")

        project = _project(self.andy)
        project.client = client_user
        project.save(update_fields=["client", "updated_at"])
        task = _task(project, self.assignee)
        task_badge = MagicMock(parent_object=task)
        audit_actions.resolve_set_vertical(task_badge, {"vertical": "design"})
        self.assertEqual(task_badge.resolution_data["action"], "set_vertical")
        self.assertEqual(task_badge.resolution_data["vertical"], "design")

        merge_badge = MagicMock()
        audit_actions.resolve_merge_clients(
            merge_badge,
            {"target_id": target_client.pk, "source_id": client_user.pk},
        )
        client_user.refresh_from_db()
        project.refresh_from_db()
        self.assertEqual(merge_badge.resolution_data["action"], "merged")
        self.assertFalse(client_user.is_active)
        self.assertEqual(project.client_id, target_client.pk)

    def test_all_day20_and_pattern_decisions_execute(self):
        ct = ContentType.objects.get_for_model(User)
        self.client_api.force_authenticate(user=self.bose)

        pattern = _audit_badge(
            owner=self.bose,
            content_type=ct,
            object_id=self.assignee.pk,
            rule_key="audit_pattern_stagnation",
        )
        follow_up = self.client_api.post(
            f"/api/v1/ai-agents/badges/{pattern.pk}/apply-option/",
            {"option_key": "pattern_follow_up", "args": {}},
            format="json",
        )
        self.assertEqual(follow_up.status_code, 200, follow_up.content)

        day20_forward = _audit_badge(
            owner=self.bose,
            content_type=ct,
            object_id=self.assignee.pk,
            rule_key="audit_stale_in_progress",
            resolution_data={"needs_bose_decision": True},
        )
        forward = self.client_api.post(
            f"/api/v1/ai-agents/badges/{day20_forward.pk}/apply-option/",
            {"option_key": "day20_forward", "args": {"user_id": self.jana.pk}},
            format="json",
        )
        self.assertEqual(forward.status_code, 200, forward.content)
        day20_forward.refresh_from_db()
        self.assertFalse(day20_forward.is_resolved)
        self.assertEqual(day20_forward.owner_id, self.jana.id)

        day20_escalate = _audit_badge(
            owner=self.bose,
            content_type=ct,
            object_id=self.assignee.pk,
            rule_key="audit_runaway_timer",
            resolution_data={"needs_bose_decision": True},
        )
        escalate = self.client_api.post(
            f"/api/v1/ai-agents/badges/{day20_escalate.pk}/apply-option/",
            {"option_key": "day20_escalate_andy", "args": {}},
            format="json",
        )
        self.assertEqual(escalate.status_code, 200, escalate.content)
        day20_escalate.refresh_from_db()
        self.assertFalse(day20_escalate.is_resolved)
        self.assertEqual(day20_escalate.escalated_to_id, self.andy.id)


class TestWeeklyScheduleAndSlack(AcceptanceBase):
    def test_beat_schedule_monday_6am_incremental(self):
        from django.conf import settings

        entry = settings.CELERY_BEAT_SCHEDULE["weekly-audit-scan"]
        self.assertEqual(entry["task"], "ai_agents.run_audit_scan")
        self.assertEqual(entry["kwargs"], {"domain": None, "incremental": True})
        # crontab fields
        sched = entry["schedule"]
        self.assertEqual(sched.hour, {6})
        self.assertEqual(sched.minute, {0})
        self.assertEqual(sched.day_of_week, {1})
        self.assertEqual(settings.TIME_ZONE, "America/Chicago")
        self.assertEqual(settings.CELERY_TIMEZONE, "America/Chicago")

    def test_slack_payload_zero_and_nonzero(self):
        account = MagicMock(workspace_name="Acceptance Workspace")
        channel = MagicMock(channel_id="C-AUDIT")
        with (
            patch("integration.models.SlackAccount.objects.filter") as accounts,
            patch("integration.models.SlackChannel.objects.filter") as channels,
            patch("integration.services.slack.SlackService") as service_class,
        ):
            accounts.return_value.first.return_value = account
            channels.return_value.first.return_value = channel
            service = service_class.return_value
            service.send_message.return_value = {"ok": True}

            _send_audit_slack_notification({}, 0, 0)
            _send_audit_slack_notification(
                {"tasks_and_time": {"created": 2, "skipped": 1}}, 2, 1
            )

            zero_payload = service.send_message.call_args_list[0].kwargs
            issue_payload = service.send_message.call_args_list[1].kwargs
            self.assertEqual(zero_payload["channel_id"], "C-AUDIT")
            self.assertEqual(
                zero_payload["text"],
                "Weekly audit scan complete. No new issues found.",
            )
            self.assertIn("2 new issues found", issue_payload["text"])
            self.assertIn("Tasks & Time: 2 new", issue_payload["text"])


class TestScanCoversArchived(AcceptanceBase):
    def test_archived_project_tasks_still_scanned(self):
        project = _project(self.andy, status="archived", name="AV Archived")
        task = _task(project, self.assignee, name="archived zero")
        engine = AuditRulesEngine()
        result = engine.run_domain_scan("tasks_and_time", incremental=False)
        self.assertEqual(result["status"], "completed")
        ct = ContentType.objects.get_for_model(Task)
        exists = Badge.objects.filter(
            content_type=ct,
            object_id=task.pk,
            rule_key="audit_zero_time_completed",
            resolved_at__isnull=True,
        ).exists()
        self.assertTrue(exists, "Archived project task not flagged — scan may exclude archived")
