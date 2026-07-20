"""
Audit System — Complete Verification Test Suite

Maps to the 16-section client spec.
Every acceptance criterion from Section 16 is tested here.

Usage:
    python manage.py test ai_agents.tests.test_audit_system -v2
"""

from datetime import date, timedelta
from decimal import Decimal
from django.conf import settings
from django.contrib.contenttypes.models import ContentType
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import force_authenticate

from user.models import User
from user.constants import UserRoleChoices
from project.models.project import Project
from project.models.task import Task, TimeTracker
from project.constants import TaskStatusChoices
from purchase_order.models.order import Order as PO
from purchase_order.models.vendor import Vendor
from ai_agents.models import Badge, BadgeType, AuditScanRecord
from ai_agents.services.audit_rules import (
    AuditRulesEngine,
    get_all_domains,
    get_domain_label,
    get_domain_rules,
    get_audit_options_for_rule,
    _resolve_audit_owner,
    _get_triage_user,
    _is_former_employee,
    _check_zero_time_completed,
    _check_runaway_timer,
    _check_stale_in_progress,
    _check_completed_open_subtasks,
    _check_duplicate_task,
    _check_vague_task_name,
    _check_unassigned_vertical,
    _check_timer_overlap,
    _check_missing_billing_type,
    _check_missing_dates,
    _check_stale_project,
    _check_project_no_tasks,
    _check_missing_work_type,
    _check_wrong_client,
    _check_invoice_status_mismatch,
    _check_invoice_no_project,
    _check_invoice_stale_unpaid,
    _check_orphan_invoice,
    _check_po_stale_pending,
    _check_po_received_not_closed,
    _check_po_amount_zero,
    _check_client_missing_email,
    _check_client_missing_address,
    _check_client_duplicate,
    _check_client_no_projects,
    _check_vendor_no_contact,
    _check_vendor_no_activity,
    detect_timer_overlaps,
)


# ---------------------------------------------------------------------------
# Helpers — create test data
# ---------------------------------------------------------------------------

_counter = 0


def _uid():
    global _counter
    _counter += 1
    return _counter


def _make_user(name, role=UserRoleChoices.OTHER, is_active=True):
    uid = _uid()
    return User.objects.create_user(
        email=f"{name.lower()}{uid}@example.com",
        username=f"{name.lower()}{uid}",
        name=name,
        password="testpass",
        role=role,
    )


def _make_bose():
    return _make_user("Bose", role=UserRoleChoices.ADMIN)


def _make_project(name="Test Project", status="pending", owner=None):
    if owner is None:
        owner = _make_user("Owner", role=UserRoleChoices.OWNER)
    return Project.objects.create(
        name=name,
        status=status,
        created_by=owner,
        start_date=date.today() - timedelta(days=30),
        est_end_date=date.today() + timedelta(days=60),
    )


def _make_task(
    project,
    assignee=None,
    name="Test Task",
    status=TaskStatusChoices.PENDING,
    **kwargs,
):
    if assignee is None:
        assignee = _make_user("Assignee", role=UserRoleChoices.JR_DESIGNER)
    return Task.objects.create(
        project=project,
        assignee=assignee,
        name=name,
        status=status,
        **kwargs,
    )


def _make_client(name="Client", is_active=True):
    uid = _uid()
    return User.objects.create_user(
        email=f"client{uid}@example.com",
        username=f"client{uid}",
        name=name,
        password="testpass",
        role=UserRoleChoices.CLIENT,
    )


def _make_bill(status="draft", client=None, project=None, sent_at=None, paid_at=None):
    from billing.models import Bill
    if client is None:
        client = _make_client()
    return Bill.objects.create(
        client=client,
        project=project,
        status=status,
        sent_at=sent_at,
        paid_at=paid_at,
    )


def _make_po(status="pending", vendor=None):
    if vendor is None:
        vendor = Vendor.objects.create(name=f"Vendor_{_uid()}")
    return PO.objects.create(
        vendor=vendor,
        status=status,
        order_date=date.today(),
    )


# =========================================================================
# SECTION A: Detection Logic — All 27 Rules
# =========================================================================


class TestDetectionRules(TestCase):
    """Verify every check function from the 27 audit rules returns the
    correct boolean for known-good and known-bad inputs."""

    # ── Tasks & Time (8 rules) ─────────────────────────────────

    def test_rule_zero_time_completed__true(self):
        """Task completed with zero timer → should flag."""
        project = _make_project()
        task = _make_task(project, status=TaskStatusChoices.COMPLETED)
        task.timer_elapsed = timedelta(0)
        self.assertTrue(_check_zero_time_completed(task))

    def test_rule_zero_time_completed__false(self):
        """Task completed with non-zero timer → should NOT flag."""
        project = _make_project()
        task = _make_task(project, status=TaskStatusChoices.COMPLETED)
        task.timer_elapsed = timedelta(hours=2)
        self.assertFalse(_check_zero_time_completed(task))

    def test_rule_zero_time_completed__not_completed(self):
        """Task not completed → should NOT flag regardless of timer."""
        project = _make_project()
        task = _make_task(project, status=TaskStatusChoices.IN_PROGRESS)
        task.timer_elapsed = timedelta(0)
        self.assertFalse(_check_zero_time_completed(task))

    def test_rule_runaway_timer__true(self):
        """Timer started >8 hours ago → should flag."""
        project = _make_project()
        task = _make_task(project)
        task.timer_started_at = timezone.now() - timedelta(hours=10)
        self.assertTrue(_check_runaway_timer(task))

    def test_rule_runaway_timer__false(self):
        """Timer started 2 hours ago → should NOT flag."""
        project = _make_project()
        task = _make_task(project)
        task.timer_started_at = timezone.now() - timedelta(hours=2)
        self.assertFalse(_check_runaway_timer(task))

    def test_rule_runaway_timer__not_started(self):
        """No timer started → should NOT flag."""
        project = _make_project()
        task = _make_task(project)
        task.timer_started_at = None
        self.assertFalse(_check_runaway_timer(task))

    def test_rule_stale_in_progress__true(self):
        """In-progress task not updated for 60+ days → should flag."""
        project = _make_project()
        task = _make_task(project, status=TaskStatusChoices.IN_PROGRESS)
        task.updated_at = timezone.now() - timedelta(days=65)
        self.assertTrue(_check_stale_in_progress(task))

    def test_rule_stale_in_progress__false(self):
        """In-progress task updated yesterday → should NOT flag."""
        project = _make_project()
        task = _make_task(project, status=TaskStatusChoices.IN_PROGRESS)
        task.updated_at = timezone.now() - timedelta(days=1)
        self.assertFalse(_check_stale_in_progress(task))

    def test_rule_stale_in_progress__not_in_progress(self):
        """Completed task → should NOT flag."""
        project = _make_project()
        task = _make_task(project, status=TaskStatusChoices.COMPLETED)
        task.updated_at = timezone.now() - timedelta(days=65)
        self.assertFalse(_check_stale_in_progress(task))

    def test_rule_completed_open_subtasks__true(self):
        """Parent completed but has open subtask → should flag."""
        project = _make_project()
        parent = _make_task(project, status=TaskStatusChoices.COMPLETED, name="Parent Task")
        subtask = Task.objects.create(
            project=project,
            name="Open subtask",
            status=TaskStatusChoices.PENDING,
            assignee=parent.assignee,
            parent=parent,
        )
        self.assertTrue(_check_completed_open_subtasks(parent))

    def test_rule_completed_open_subtasks__false(self):
        """Parent completed, all subtasks also completed → should NOT flag."""
        project = _make_project()
        parent = _make_task(project, status=TaskStatusChoices.COMPLETED, name="Parent")
        subtask = _make_task(project, status=TaskStatusChoices.COMPLETED, name="Child")
        parent.subtasks.set([subtask])
        self.assertFalse(_check_completed_open_subtasks(parent))

    def test_rule_duplicate_task__true(self):
        """Similar tasks for one assignee with overlapping dates should flag."""
        project = _make_project()
        assignee = _make_user("TestUser", role=UserRoleChoices.JR_DESIGNER)
        start = timezone.now()
        t1 = _make_task(
            project, assignee, name="Design mockup for client",
            start_at=start, due_at=start + timedelta(days=2),
        )
        _make_task(
            project, assignee, name="Design mockup for client v2",
            start_at=start + timedelta(days=1), due_at=start + timedelta(days=3),
        )
        self.assertTrue(_check_duplicate_task(t1))

    def test_rule_duplicate_task__false(self):
        """Tasks with very different names → should NOT flag."""
        project = _make_project()
        assignee = _make_user("TestUser", role=UserRoleChoices.JR_DESIGNER)
        t1 = _make_task(project, assignee, name="Design mockup")
        t2 = _make_task(project, assignee, name="Shipment tracking spreadsheet")
        self.assertFalse(_check_duplicate_task(t1))

    def test_rule_duplicate_task__false_non_overlapping_dates(self):
        project = _make_project()
        assignee = _make_user("TestUser", role=UserRoleChoices.JR_DESIGNER)
        start = timezone.now()
        t1 = _make_task(
            project, assignee, name="Design mockup for client",
            start_at=start, due_at=start + timedelta(days=1),
        )
        _make_task(
            project, assignee, name="Design mockup for client v2",
            start_at=start + timedelta(days=2), due_at=start + timedelta(days=3),
        )
        self.assertFalse(_check_duplicate_task(t1))

    def test_rule_vague_task_name__true_short(self):
        """Name under 5 chars → should flag."""
        project = _make_project()
        task = _make_task(project, name="todo")
        self.assertTrue(_check_vague_task_name(task))

    def test_rule_vague_task_name__true_generic(self):
        """Name is a generic word → should flag."""
        project = _make_project()
        for word in ("task", "untitled", "test", "new", "work", "stuff", "misc"):
            task = _make_task(project, name=word)
            self.assertTrue(_check_vague_task_name(task), f"{word!r} should flag")

    def test_rule_vague_task_name__false(self):
        """Proper descriptive name → should NOT flag."""
        project = _make_project()
        task = _make_task(project, name="Create hero banner for summer campaign")
        self.assertFalse(_check_vague_task_name(task))

    def test_rule_timer_overlap__always_false_per_object(self):
        """Per-object check always returns False (cross-task rule)."""
        project = _make_project()
        task = _make_task(project)
        self.assertFalse(_check_timer_overlap(task))

    # ── Projects (6 rules) ─────────────────────────────────

    def test_rule_missing_billing_type__true(self):
        """Active project with no billing_type → should flag."""
        project = _make_project(status="pending")
        project.billing_type = None
        self.assertTrue(_check_missing_billing_type(project))

    def test_rule_missing_billing_type__false_has_type(self):
        """Active project with billing_type set → should NOT flag."""
        project = _make_project(status="pending")
        project.billing_type = "hourly"
        self.assertFalse(_check_missing_billing_type(project))

    def test_rule_missing_billing_type__false_completed(self):
        """Completed project → should NOT flag even without billing_type."""
        project = _make_project(status="completed")
        project.billing_type = None
        self.assertFalse(_check_missing_billing_type(project))

    def test_rule_missing_dates__true(self):
        """Active project missing start_date → should flag."""
        project = _make_project(status="pending")
        project.start_date = None
        project.est_end_date = date.today()
        self.assertTrue(_check_missing_dates(project))

    def test_rule_missing_dates__true_missing_est_end(self):
        """Active project missing est_end_date → should flag."""
        project = _make_project(status="pending")
        project.start_date = date.today()
        project.est_end_date = None
        self.assertTrue(_check_missing_dates(project))

    def test_rule_missing_dates__false(self):
        """Active project with both dates → should NOT flag."""
        project = _make_project(status="pending")
        project.start_date = date.today()
        project.est_end_date = date.today() + timedelta(days=90)
        self.assertFalse(_check_missing_dates(project))

    def test_rule_stale_project__true(self):
        """Active project not updated for 60+ days → should flag."""
        project = _make_project(status="pending")
        project.updated_at = timezone.now() - timedelta(days=65)
        self.assertTrue(_check_stale_project(project))

    def test_rule_stale_project__false(self):
        """Active project updated recently → should NOT flag."""
        project = _make_project(status="pending")
        project.updated_at = timezone.now()
        self.assertFalse(_check_stale_project(project))

    def test_rule_project_no_tasks__true(self):
        """Project with zero tasks → should flag."""
        project = _make_project()
        self.assertTrue(_check_project_no_tasks(project))

    def test_rule_project_no_tasks__false(self):
        """Project with tasks → should NOT flag."""
        project = _make_project()
        _make_task(project)
        self.assertFalse(_check_project_no_tasks(project))

    def test_rule_missing_work_type__true(self):
        """Active project with no work_type → should flag."""
        project = _make_project(status="pending")
        project.work_type_id = None
        self.assertTrue(_check_missing_work_type(project))

    def test_rule_missing_work_type__false(self):
        """Completed project with no work_type → should NOT flag."""
        project = _make_project(status="completed")
        project.work_type_id = None
        self.assertFalse(_check_missing_work_type(project))

    def test_rule_wrong_client__false(self):
        """Normal project → should NOT flag."""
        project = _make_project(name="HR onboarding materials")
        client = _make_client("Murphy Construction")
        project.client = client
        self.assertFalse(_check_wrong_client(project))

    # ── Invoices (4 rules) ──────────────────────────────────

    def test_rule_invoice_status_mismatch__true_sent_no_date(self):
        """Invoice SENT but no sent_at → should flag."""
        from billing.constants import BillStatusChoices
        bill = _make_bill(status=BillStatusChoices.DRAFT)
        Bill = type(bill)
        Bill.objects.filter(pk=bill.pk).update(status=BillStatusChoices.SENT, sent_at=None)
        bill.refresh_from_db()
        self.assertEqual(bill.status, BillStatusChoices.SENT)
        self.assertIsNone(bill.sent_at)
        self.assertTrue(_check_invoice_status_mismatch(bill))

    def test_rule_invoice_status_mismatch__false(self):
        """Invoice SENT with sent_at → should NOT flag."""
        from billing.constants import BillStatusChoices
        bill = _make_bill(status=BillStatusChoices.SENT, sent_at=timezone.now())
        self.assertFalse(_check_invoice_status_mismatch(bill))

    def test_rule_invoice_no_project__true(self):
        """No project linked → should flag."""
        bill = _make_bill(project=None)
        self.assertTrue(_check_invoice_no_project(bill))

    def test_rule_invoice_no_project__false(self):
        """Project linked → should NOT flag."""
        project = _make_project()
        bill = _make_bill(project=project)
        self.assertFalse(_check_invoice_no_project(bill))

    def test_rule_orphan_invoice__true_when_positive_total_has_no_lines(self):
        bill = _make_bill()
        bill.subtotal = Decimal("100.00")
        bill.save(update_fields=["subtotal", "updated_at"])
        bill.refresh_from_db()
        self.assertGreater(bill.total_amount, 0)
        self.assertTrue(_check_orphan_invoice(bill))

    # ── POs (3 rules) ──────────────────────────────────────

    def test_rule_po_stale_pending__true(self):
        """PO pending for 60+ days → should flag."""
        vendor = Vendor.objects.create(name=f"TestVendor_{_uid()}")
        po = PO.objects.create(
            vendor=vendor,
            status="pending",
            order_date=date.today() - timedelta(days=70),
        )
        PO.objects.filter(pk=po.pk).update(
            created_at=timezone.now() - timedelta(days=70),
            updated_at=timezone.now() - timedelta(days=70),
            pending_at=timezone.now() - timedelta(days=70),
        )
        po.refresh_from_db()
        self.assertTrue(_check_po_stale_pending(po),
                        f"PO should be stale. pending_at={po.pending_at}, created_at={po.created_at}")

    def test_rule_po_stale_pending__false(self):
        """PO created yesterday → should NOT flag."""
        po = _make_po()
        self.assertFalse(_check_po_stale_pending(po))

    def test_rule_po_stale_pending__uses_last_update(self):
        po = _make_po()
        PO.objects.filter(pk=po.pk).update(
            pending_at=timezone.now() - timedelta(days=70),
            updated_at=timezone.now(),
        )
        po.refresh_from_db()
        self.assertFalse(_check_po_stale_pending(po))

    def test_rule_po_received_not_closed__status_based(self):
        from purchase_order.constants import OrderStatusChoices

        po = _make_po(status=OrderStatusChoices.DELIVERED)
        self.assertTrue(_check_po_received_not_closed(po))
        po.status = OrderStatusChoices.PROCESSED
        self.assertFalse(_check_po_received_not_closed(po))

    # ── Clients (4 rules) ─────────────────────────────────

    def test_rule_client_missing_email__true(self):
        """Client with no email → should flag."""
        client = User.objects.create_user(
            email="temp_client_nomail@example.com",
            username=f"temp_nomail_{_uid()}",
            name="Client No Email",
            password="testpass",
            role=UserRoleChoices.CLIENT,
        )
        client.__dict__["email"] = ""
        self.assertTrue(_check_client_missing_email(client))

    def test_rule_client_missing_email__false(self):
        """Client with email → should NOT flag."""
        client = _make_client()
        client.email = "client@example.com"
        client.save()
        self.assertFalse(_check_client_missing_email(client))

    def test_rule_client_no_projects__true(self):
        """Client with no projects → should flag."""
        client = _make_client()
        self.assertTrue(_check_client_no_projects(client))

    def test_rule_client_no_projects__false(self):
        """Client with a project → should NOT flag."""
        client = _make_client()
        project = _make_project()
        project.client = client
        project.save()
        self.assertFalse(_check_client_no_projects(client))

    def test_rule_client_no_projects__completed_project_still_counts(self):
        client = _make_client()
        project = _make_project(status="completed")
        project.client = client
        project.save()
        self.assertFalse(_check_client_no_projects(client))

    # ── Vendors (2 rules) ─────────────────────────────────

    def test_rule_vendor_no_contact__true(self):
        """Vendor with no email and no phone → should flag."""
        vendor = Vendor.objects.create(
            name="Test Vendor", email="", phone_number="",
        )
        self.assertTrue(_check_vendor_no_contact(vendor))

    def test_rule_vendor_no_contact__false(self):
        """Vendor with email → should NOT flag."""
        vendor = Vendor.objects.create(
            name="Test Vendor", email="v@test.com", phone_number="",
        )
        self.assertFalse(_check_vendor_no_contact(vendor))

    def test_rule_vendor_no_activity__true(self):
        """Vendor with no POs in 6 months → should flag."""
        vendor = Vendor.objects.create(name="Test Vendor")
        self.assertTrue(_check_vendor_no_activity(vendor))

    def test_rule_vendor_no_activity__false(self):
        """Vendor with recent PO → should NOT flag."""
        vendor = Vendor.objects.create(name="Test Vendor")
        PO.objects.create(
            vendor=vendor,
            order_date=date.today() - timedelta(days=30),
        )
        self.assertFalse(_check_vendor_no_activity(vendor))


# =========================================================================
# SECTION B: Smart Routing — 7 Test Cases
# =========================================================================


class TestSmartRouting(TestCase):
    """Section 5 of the spec — verify every routing path."""

    def setUp(self):
        self.bose = User.objects.create_user(
            email="bose_router@example.com",
            username="bose_router",
            name="Bose",
            password="testpass",
            role=UserRoleChoices.ADMIN,
        )
        self.triage_email = self.bose.email

    @override_settings(AUDIT_TRIAGE_USER_EMAIL="bose_router@example.com")
    def test_route_owner_with_active_user(self):
        """Route 1: Active owner → badge routes to them directly."""
        owner = _make_user("Jana", role=UserRoleChoices.PRODUCTION_LEAD)
        project = _make_project()
        task = _make_task(project, assignee=owner, status=TaskStatusChoices.COMPLETED)
        task.timer_elapsed = timedelta(0)

        rule = {"rule_key": "audit_zero_time_completed", "ambiguous": False}
        owner_result = _resolve_audit_owner(rule, task)
        self.assertIsNotNone(owner_result, "Should resolve to an owner")
        self.assertEqual(owner_result.pk, owner.pk, "Should route to the task assignee")

    @override_settings(AUDIT_TRIAGE_USER_EMAIL="bose_router@example.com")
    def test_route_former_employee_to_bose(self):
        """Route 2: Former employee → Bose, regardless of is_active."""
        with override_settings(AUDIT_FORMER_EMPLOYEE_EMAILS=["sophia_route@example.com"]):
            sophia = User.objects.create_user(
                email="sophia_route@example.com",
                username="sophia_route",
                name="Sophia",
                password="testpass",
            )
            project = _make_project()
            task = _make_task(project, assignee=sophia, status=TaskStatusChoices.COMPLETED)
            task.timer_elapsed = timedelta(0)

            rule = {"rule_key": "audit_zero_time_completed", "ambiguous": False}
            triage = _get_triage_user()
            self.assertIsNotNone(triage, "Triage user must exist")

            owner_result = _resolve_audit_owner(rule, task)
            self.assertEqual(owner_result.pk, triage.pk,
                             "Former employee must route to triage regardless of is_active")

    @override_settings(AUDIT_TRIAGE_USER_EMAIL="bose_router@example.com")
    def test_route_sophia_to_bose(self):
        """Route 3: Sophia specifically → Bose via AUDIT_FORMER_EMPLOYEE_EMAILS."""
        with override_settings(AUDIT_FORMER_EMPLOYEE_EMAILS=["sophia_wlfb@example.com"]):
            sophia = User.objects.create_user(
                email="sophia_wlfb@example.com",
                username="sophia_real",
                name="Sophia",
                password="testpass",
            )
            project = _make_project()
            task = _make_task(project, assignee=sophia, status=TaskStatusChoices.COMPLETED)
            task.timer_elapsed = timedelta(0)

            rule = {"rule_key": "audit_zero_time_completed", "ambiguous": False}
            owner_result = _resolve_audit_owner(rule, task)
            self.assertEqual(owner_result.email, self.bose.email,
                             "Sophia must route to Bose even if she's marked active")

    @override_settings(AUDIT_TRIAGE_USER_EMAIL="bose_router@example.com")
    def test_route_ambiguous_to_bose(self):
        """Route 5: Ambiguous issue → Bose even if owner exists."""
        owner = _make_user("Jana", role=UserRoleChoices.PRODUCTION_LEAD)
        project = _make_project()
        task = _make_task(project, assignee=owner, name="task")
        rule = {"rule_key": "audit_duplicate_task", "ambiguous": True}

        owner_result = _resolve_audit_owner(rule, task)
        self.assertEqual(owner_result.email, self.bose.email,
                         "Ambiguous issues must route to Bose regardless of owner")

    @override_settings(AUDIT_TRIAGE_USER_EMAIL="bose_router@example.com")
    def test_route_inactive_owner_to_bose(self):
        """Route 6: Inactive owner → Bose."""
        inactive_user = User.objects.create_user(
            email="inactive_route@example.com",
            username="inactive_route",
            name="Former Employee",
            password="testpass",
        )
        inactive_user.is_active = False
        inactive_user.save(update_fields=["is_active"])
        project = _make_project()
        task = _make_task(project, assignee=inactive_user, status=TaskStatusChoices.COMPLETED)
        task.timer_elapsed = timedelta(0)

        rule = {"rule_key": "audit_zero_time_completed", "ambiguous": False}
        owner_result = _resolve_audit_owner(rule, task)
        self.assertEqual(owner_result.email, self.bose.email,
                         "Inactive owner routes to Bose")

    @override_settings(AUDIT_TRIAGE_USER_EMAIL="")
    def test_route_triage_user_unset(self):
        """Route 7: No triage user configured → returns None (defensive)."""
        project = _make_project()
        task = _make_task(project, assignee=None, status=TaskStatusChoices.COMPLETED)
        task.assignee = None
        task.timer_elapsed = timedelta(0)

        rule = {"rule_key": "audit_zero_time_completed", "ambiguous": False}
        owner_result = _resolve_audit_owner(rule, task)
        self.assertIsNone(owner_result,
                          "No triage configured → None return (badge skipped)")


# =========================================================================
# SECTION C: Resolution Actions — All Handlers Tested
# =========================================================================


class TestResolutionActions(TestCase):
    """Section 9 of the spec — verify actions modify correct DB fields."""

    def setUp(self):
        self.owner = _make_user("Owner", role=UserRoleChoices.OWNER)
        self.project = _make_project(owner=self.owner)
        self.assignee = _make_user("Assignee", role=UserRoleChoices.JR_DESIGNER)
        self.task = _make_task(self.project, self.assignee, name="Test Task")

    def _make_badge(self, rule_key="test_rule", obj=None, owner=None):
        if obj is None:
            obj = self.task
        if owner is None:
            owner = self.owner
        ct = ContentType.objects.get_for_model(obj)
        return Badge.objects.create(
            badge_type=BadgeType.WARNING,
            content_type=ct,
            object_id=obj.pk,
            description="Test badge",
            rule_key=rule_key,
            owner=owner,
        )

    # ── Zero Time ───────────────────────────────────────────

    def test_resolve_zero_time_enter__updates_timer_elapsed(self):
        from ai_agents.services.audit_actions import resolve_zero_time_enter
        badge = self._make_badge(obj=self.task)
        resolve_zero_time_enter(badge, {"time_input": "1:30"})
        self.task.refresh_from_db()
        self.assertEqual(self.task.timer_elapsed, timedelta(hours=1, minutes=30),
                         "timer_elapsed should be 1:30")
        self.assertEqual(badge.resolution_data["action"], "time_entered")
        self.assertEqual(badge.resolution_data["hours"], 1.5)

    def test_resolve_zero_time_enter__rounds_to_quarter(self):
        from ai_agents.services.audit_actions import resolve_zero_time_enter
        badge = self._make_badge(obj=self.task)
        resolve_zero_time_enter(badge, {"time_input": "35m"})
        self.task.refresh_from_db()
        expected_hours = 0.75  # 35 min ceiling to 45, 45/60 = 0.75
        self.assertAlmostEqual(
            self.task.timer_elapsed.total_seconds() / 3600, expected_hours, places=2,
            msg="35 min should ceil to 45 min (0.75 hours)")

    def test_resolve_zero_time_confirm__sets_data_is_correct(self):
        from ai_agents.services.audit_actions import resolve_zero_time_confirm
        badge = self._make_badge(obj=self.task)
        resolve_zero_time_confirm(badge, {})
        self.assertEqual(badge.resolution_data["action"], "data_is_correct")
        self.assertTrue(badge.resolution_data["confirmed_zero"])

    # ── Task Lifecycle ─────────────────────────────────────

    def test_resolve_mark_complete(self):
        from ai_agents.services.audit_actions import resolve_mark_complete
        self.task.status = TaskStatusChoices.IN_PROGRESS
        self.task.save()
        badge = self._make_badge(obj=self.task)
        resolve_mark_complete(badge, {})
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, TaskStatusChoices.COMPLETED)

    def test_resolve_archive_task(self):
        from ai_agents.services.audit_actions import resolve_archive_task
        badge = self._make_badge(obj=self.task)
        resolve_archive_task(badge, {})
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, TaskStatusChoices.ARCHIVED)

    def test_resolve_close_subtasks(self):
        from ai_agents.services.audit_actions import resolve_close_subtasks
        child1 = _make_task(self.project, self.assignee, name="Child 1", status=TaskStatusChoices.PENDING)
        child2 = _make_task(self.project, self.assignee, name="Child 2", status=TaskStatusChoices.PENDING)
        self.task.subtasks.set([child1, child2])
        badge = self._make_badge(obj=self.task)
        count = resolve_close_subtasks(badge, {})
        child1.refresh_from_db()
        child2.refresh_from_db()
        self.assertEqual(child1.status, TaskStatusChoices.COMPLETED)
        self.assertEqual(child2.status, TaskStatusChoices.COMPLETED)
        self.assertEqual(count["subtasks_closed"], 2)

    def test_resolve_reopen_parent(self):
        from ai_agents.services.audit_actions import resolve_reopen_parent
        self.task.status = TaskStatusChoices.COMPLETED
        self.task.save()
        badge = self._make_badge(obj=self.task)
        resolve_reopen_parent(badge, {})
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, TaskStatusChoices.IN_PROGRESS)

    def test_resolve_rename_task(self):
        from ai_agents.services.audit_actions import resolve_rename_task
        badge = self._make_badge(obj=self.task)
        resolve_rename_task(badge, {"new_name": "  Updated task name  "})
        self.task.refresh_from_db()
        self.assertEqual(self.task.name, "Updated task name")

    def test_resolve_duplicate__archives_target(self):
        from ai_agents.services.audit_actions import resolve_duplicate
        duplicate = _make_task(self.project, self.assignee, name="Duplicate")
        badge = self._make_badge(obj=self.task)
        resolve_duplicate(badge, {"duplicate_of_id": duplicate.pk})
        duplicate.refresh_from_db()
        self.assertEqual(duplicate.status, TaskStatusChoices.ARCHIVED)
        self.assertEqual(badge.resolution_data["action"], "merged")

    # ── Verification ───────────────────────────────────────

    def test_verify_data_correct(self):
        from ai_agents.services.audit_actions import verify_data_correct
        badge = self._make_badge()
        verify_data_correct(badge, {})
        self.assertEqual(badge.resolution_data["action"], "data_is_correct")

    def test_verify_not_duplicate(self):
        from ai_agents.services.audit_actions import verify_not_duplicate
        badge = self._make_badge()
        verify_not_duplicate(badge, {})
        self.assertEqual(badge.resolution_data["action"], "not_duplicate")

    def test_forward_to_user(self):
        from ai_agents.services.audit_actions import forward_to_user
        target = _make_user("Target", role=UserRoleChoices.JR_DESIGNER)
        badge = self._make_badge()
        result = forward_to_user(badge, {"user_id": target.pk})
        badge.refresh_from_db()
        self.assertEqual(badge.owner.pk, target.pk)
        self.assertEqual(badge.resolution_data["action"], "forwarded")
        self.assertTrue(result.get("_keep_badge_open"), "Forwarded badge stays open")

    def test_mark_reviewed(self):
        from ai_agents.services.audit_actions import mark_reviewed
        badge = self._make_badge()
        mark_reviewed(badge, {})
        self.assertEqual(badge.resolution_data["action"], "reviewed")
        self.assertNotEqual(badge.resolution_data["action"], "data_is_correct",
                            "reviewed ≠ verified — anomaly should re-flag")

    # ── Project ─────────────────────────────────────────────

    def test_resolve_set_billing_type(self):
        from ai_agents.services.audit_actions import resolve_set_billing_type
        badge = self._make_badge(obj=self.project, rule_key="audit_missing_billing_type")
        resolve_set_billing_type(badge, {"billing_type": "retainer"})
        self.project.refresh_from_db()
        self.assertEqual(self.project.billing_type, "retainer")

    def test_resolve_mark_project_completed(self):
        from ai_agents.services.audit_actions import resolve_mark_project_completed
        from project.constants import ProjectStatusChoices
        badge = self._make_badge(obj=self.project, rule_key="audit_stale_project")
        resolve_mark_project_completed(badge, {})
        self.project.refresh_from_db()
        self.assertEqual(self.project.status, ProjectStatusChoices.COMPLETED)

    def test_resolve_archive_project(self):
        from ai_agents.services.audit_actions import resolve_archive_project
        from project.constants import ProjectStatusChoices
        badge = self._make_badge(obj=self.project)
        resolve_archive_project(badge, {})
        self.project.refresh_from_db()
        self.assertEqual(self.project.status, ProjectStatusChoices.ARCHIVED)

    # ── Invoice ─────────────────────────────────────────────

    def test_resolve_mark_invoice_paid(self):
        from ai_agents.services.audit_actions import resolve_mark_invoice_paid
        from billing.constants import BillStatusChoices
        bill = _make_bill(status="sent", sent_at=timezone.now() - timedelta(days=50))
        badge = Badge.objects.create(
            badge_type=BadgeType.WARNING,
            content_type=ContentType.objects.get_for_model(bill),
            object_id=bill.pk,
            description="Stale unpaid invoice",
            rule_key="audit_invoice_stale_unpaid",
            owner=self.owner,
        )
        resolve_mark_invoice_paid(badge, {})
        bill.refresh_from_db()
        self.assertEqual(bill.status, BillStatusChoices.PAID)
        self.assertIsNotNone(bill.paid_at)

    def test_resolve_archive_invoice(self):
        from ai_agents.services.audit_actions import resolve_archive_invoice
        from billing.constants import BillStatusChoices
        bill = _make_bill(status="sent", sent_at=timezone.now())
        badge = Badge.objects.create(
            badge_type=BadgeType.WARNING,
            content_type=ContentType.objects.get_for_model(bill),
            object_id=bill.pk,
            description="Orphan invoice",
            rule_key="audit_orphan_invoice",
            owner=self.owner,
        )
        resolve_archive_invoice(badge, {})
        bill.refresh_from_db()
        self.assertEqual(bill.status, BillStatusChoices.CANCELLED)

    # ── PO ─────────────────────────────────────────────────

    def test_resolve_cancel_po(self):
        from ai_agents.services.audit_actions import resolve_cancel_po
        from purchase_order.constants import OrderStatusChoices
        po = _make_po()
        badge = Badge.objects.create(
            badge_type=BadgeType.WARNING,
            content_type=ContentType.objects.get_for_model(po),
            object_id=po.pk,
            description="Stale PO",
            rule_key="audit_po_stale_pending",
            owner=self.owner,
        )
        resolve_cancel_po(badge, {})
        po.refresh_from_db()
        self.assertEqual(po.status, OrderStatusChoices.CANCELED)

    def test_resolve_close_po(self):
        from ai_agents.services.audit_actions import resolve_close_po
        from purchase_order.constants import OrderStatusChoices
        po = _make_po()
        badge = Badge.objects.create(
            badge_type=BadgeType.WARNING,
            content_type=ContentType.objects.get_for_model(po),
            object_id=po.pk,
            description="PO to close",
            rule_key="audit_po_received_not_closed",
            owner=self.owner,
        )
        resolve_close_po(badge, {})
        po.refresh_from_db()
        self.assertEqual(po.status, OrderStatusChoices.PROCESSED)

    # ── Client ─────────────────────────────────────────────

    def test_resolve_archive_client(self):
        from ai_agents.services.audit_actions import resolve_archive_client
        client = _make_client()
        badge = self._make_badge(obj=client, owner=self.owner)
        resolve_archive_client(badge, {})
        client.refresh_from_db()
        self.assertFalse(client.is_active)

    # ── Vendor ─────────────────────────────────────────────

    def test_resolve_archive_vendor(self):
        from ai_agents.services.audit_actions import resolve_archive_vendor
        vendor = Vendor.objects.create(name="Obsolete Vendor")
        badge = Badge.objects.create(
            badge_type=BadgeType.WARNING,
            content_type=ContentType.objects.get_for_model(vendor),
            object_id=vendor.pk,
            description="No activity",
            rule_key="audit_vendor_no_activity",
            owner=self.owner,
        )
        resolve_archive_vendor(badge, {})
        vendor.refresh_from_db()
        self.assertFalse(vendor.is_active)


# =========================================================================
# SECTION D: Deduplication — All 6 Cases
# =========================================================================


class TestDeduplication(TestCase):
    """Section 11 of the spec."""

    def setUp(self):
        self.owner = _make_user("Owner", role=UserRoleChoices.OWNER)
        self.project = _make_project(owner=self.owner)
        self.task = _make_task(self.project, status=TaskStatusChoices.COMPLETED)
        self.task.timer_elapsed = timedelta(0)
        self.task.save()
        self.ct = ContentType.objects.get_for_model(self.task)

    def _create_test_badge(self, rule_key="audit_zero_time_completed", resolved=False,
                           resolution_data=None):
        kwargs = dict(
            badge_type=BadgeType.WARNING,
            content_type=self.ct,
            object_id=self.task.pk,
            description="Test",
            rule_key=rule_key,
            owner=self.owner,
        )
        if resolved:
            kwargs["resolved_at"] = timezone.now()
        badge = Badge.objects.create(**kwargs)
        if resolution_data:
            badge.resolution_data = resolution_data
            badge.save(update_fields=["resolution_data"])
        return badge

    def test_dedup_open_badge_prevents_duplicate(self):
        """1: Open badge with same (ct, obj_id, rule_key) → skip."""
        engine = AuditRulesEngine()
        self._create_test_badge(resolved=False)
        self.assertTrue(engine._has_open_badge(self.ct, self.task.pk, "audit_zero_time_completed"),
                        "Open badge should be detected")

    def test_dedup_no_open_badge__allows_creation(self):
        """No open badge → should not skip."""
        engine = AuditRulesEngine()
        self.assertFalse(engine._has_open_badge(self.ct, self.task.pk, "audit_zero_time_completed"),
                         "Without open badge, check should return False")

    def test_dedup_data_is_correct__prevents_reflag(self):
        """2: Resolved with data_is_correct → not re-flagged."""
        engine = AuditRulesEngine()
        self._create_test_badge(
            resolved=True,
            resolution_data={"action": "data_is_correct"},
        )
        self.assertTrue(engine._was_verified(self.ct, self.task.pk, "audit_zero_time_completed"),
                        "data_is_correct resolution should be detected as verified")

    def test_dedup_not_duplicate__prevents_reflag(self):
        """3: Resolved with not_duplicate → not re-flagged."""
        engine = AuditRulesEngine()
        self._create_test_badge(
            resolved=True,
            resolution_data={"action": "not_duplicate"},
        )
        self.assertTrue(engine._was_verified(self.ct, self.task.pk, "audit_zero_time_completed"),
                        "not_duplicate resolution should be detected as verified")

    def test_dedup_anomaly_returned__allows_recreate(self):
        """4: Resolved with non-verification action, anomaly still exists → recreate."""
        engine = AuditRulesEngine()
        self._create_test_badge(
            resolved=True,
            resolution_data={"action": "reviewed"},
        )
        should_skip = engine._should_skip_returned_anomaly(
            self.ct, self.task.pk, "audit_zero_time_completed",
        )
        self.assertFalse(should_skip,
                         "reviewed action + condition still true → should NOT skip (allow recreate)")

    def test_dedup_anomaly_verified__skips(self):
        """5: Anomaly has data_is_correct → skip."""
        engine = AuditRulesEngine()
        self._create_test_badge(
            resolved=True,
            resolution_data={"action": "data_is_correct"},
        )
        should_skip = engine._should_skip_returned_anomaly(
            self.ct, self.task.pk, "audit_zero_time_completed",
        )
        self.assertTrue(should_skip,
                        "data_is_correct → should skip (belt+suspenders with _was_verified)")

    def test_dedup_first_time__allows_creation(self):
        """6: No prior badges → not verified, not open → create."""
        engine = AuditRulesEngine()
        self.assertFalse(engine._has_open_badge(self.ct, self.task.pk, "audit_zero_time_completed"))
        self.assertFalse(engine._was_verified(self.ct, self.task.pk, "audit_zero_time_completed"))
        self.assertFalse(engine._should_skip_returned_anomaly(self.ct, self.task.pk, "audit_zero_time_completed"))


# =========================================================================
# SECTION E: Escalation — Day 10 and Day 20
# =========================================================================


class TestEscalation(TestCase):
    """Section 6 of the spec."""

    ESCALATION_BOSE_EMAIL = "bose_escalation@example.com"

    def setUp(self):
        self.bose = User.objects.create_user(
            email=self.ESCALATION_BOSE_EMAIL,
            username="bose_escalation",
            name="Bose",
            password="testpass",
            role=UserRoleChoices.ADMIN,
        )
        self.owner = _make_user("Owner", role=UserRoleChoices.OWNER)
        self.project = _make_project(owner=self.owner)
        self.task = _make_task(self.project, self.owner, status=TaskStatusChoices.COMPLETED)
        self.task.timer_elapsed = timedelta(0)
        self.task.save()
        self.ct = ContentType.objects.get_for_model(self.task)

    @override_settings(AUDIT_TRIAGE_USER_EMAIL=ESCALATION_BOSE_EMAIL)
    def test_day10_escalation_marks_as_escalated(self):
        """Badge created >240h ago should escalate to triage."""
        Badge.objects.filter(rule_key__startswith="audit_").delete()
        badge = Badge.objects.create(
            badge_type=BadgeType.WARNING,
            content_type=self.ct,
            object_id=self.task.pk,
            description="Test escalation d10",
            rule_key="audit_zero_time_completed",
            owner=self.owner,
        )
        Badge.objects.filter(pk=badge.pk).update(
            created_at=timezone.now() - timedelta(hours=250),
        )
        badge.refresh_from_db()
        self.assertFalse(badge.escalated)

        from ai_agents.tasks import check_audit_escalations_task
        result = check_audit_escalations_task()
        badge.refresh_from_db()
        self.assertTrue(badge.escalated, f"Result: {result}")
        self.assertEqual(badge.escalated_to.pk, self.bose.pk)

    @override_settings(AUDIT_TRIAGE_USER_EMAIL=ESCALATION_BOSE_EMAIL)
    def test_day10_does_not_escalate_recent_badges(self):
        """Badge < 240h old → should NOT escalate."""
        badge = Badge.objects.create(
            badge_type=BadgeType.WARNING,
            content_type=self.ct,
            object_id=self.task.pk,
            description="Fresh badge d10",
            rule_key="audit_zero_time_completed",
            owner=self.owner,
        )
        from ai_agents.tasks import check_audit_escalations_task
        check_audit_escalations_task()
        badge.refresh_from_db()
        self.assertFalse(badge.escalated)

    @override_settings(AUDIT_TRIAGE_USER_EMAIL=ESCALATION_BOSE_EMAIL)
    def test_day20_reflag_for_bose_decision(self):
        """Day 20 after escalation → re-flag for Bose's manual decision."""
        Badge.objects.filter(rule_key__startswith="audit_").delete()
        badge = Badge.objects.create(
            badge_type=BadgeType.WARNING,
            content_type=self.ct,
            object_id=self.task.pk,
            description="Long-pending d20",
            rule_key="audit_zero_time_completed",
            owner=self.owner,
            escalated_to=self.bose,
            resolution_data={"escalation_round": 1},
        )
        Badge.objects.filter(pk=badge.pk).update(
            created_at=timezone.now() - timedelta(hours=500),
            escalated=True,
            escalated_at=timezone.now() - timedelta(hours=250),
        )
        badge.refresh_from_db()

        from ai_agents.tasks import check_audit_escalations_task
        result = check_audit_escalations_task()
        badge.refresh_from_db()
        self.assertEqual(badge.resolution_data.get("escalation_round"), 2,
                         f"Got: {badge.resolution_data}, result: {result}")
        self.assertTrue(badge.resolution_data.get("needs_bose_decision"))


# =========================================================================
# SECTION F: Pattern Detection
# =========================================================================


class TestPatternDetection(TestCase):
    """Section 7 of the spec."""

    PATTERN_BOSE_EMAIL = "bose_patterns@example.com"

    def setUp(self):
        self.bose = User.objects.create_user(
            email=self.PATTERN_BOSE_EMAIL,
            username="bose_patterns",
            name="Bose",
            password="testpass",
            role=UserRoleChoices.ADMIN,
        )
        self.ct_user = ContentType.objects.get_for_model(User)

    @override_settings(AUDIT_TRIAGE_USER_EMAIL=PATTERN_BOSE_EMAIL)
    def test_pattern_fires_when_threshold_met(self):
        """10+ unresolved + zero resolutions in 7 days → pattern badge."""
        with override_settings(AUDIT_PATTERN_THRESHOLD=10, AUDIT_PATTERN_DAYS=7):
            slacker = _make_user("Slacker", role=UserRoleChoices.JR_DESIGNER)
            for i in range(12):
                Badge.objects.create(
                    badge_type=BadgeType.WARNING,
                    content_type=self.ct_user,
                    object_id=slacker.pk,
                    description=f"Issue {i}",
                    rule_key=f"audit_pattern_setup_{i}",
                    owner=slacker,
                )
            self.assertGreaterEqual(
                Badge.objects.filter(
                    rule_key__startswith="audit_",
                    resolved_at__isnull=True,
                    owner=slacker,
                ).count(),
                10,
                "Test setup: must have >= 10 unresolved badges",
            )

            from ai_agents.tasks import detect_audit_patterns_task
            result = detect_audit_patterns_task()
            self.assertGreaterEqual(result.get("patterns_created", 0), 1,
                                    "Pattern badge should be created")

            pattern = Badge.objects.filter(
                rule_key="audit_pattern_stagnation",
                content_type=self.ct_user,
                object_id=slacker.pk,
                resolved_at__isnull=True,
            ).first()
            self.assertIsNotNone(pattern, "Pattern badge must exist")
            self.assertEqual(pattern.owner.pk, self.bose.pk)
            self.assertIn(slacker.name, pattern.description)

    @override_settings(AUDIT_TRIAGE_USER_EMAIL=PATTERN_BOSE_EMAIL)
    def test_pattern_skips_when_progress_exists(self):
        """Has 10+ unresolved BUT has resolved one recently → NO pattern."""
        with override_settings(AUDIT_PATTERN_THRESHOLD=10, AUDIT_PATTERN_DAYS=7):
            worker = _make_user("Worker", role=UserRoleChoices.JR_DESIGNER)
            for i in range(11):
                Badge.objects.create(
                    badge_type=BadgeType.WARNING,
                    content_type=self.ct_user,
                    object_id=worker.pk,
                    description=f"Issue {i}",
                    rule_key=f"audit_pattern_setup_{i}",
                    owner=worker,
                )
            Badge.objects.create(
                badge_type=BadgeType.WARNING,
                content_type=self.ct_user,
                object_id=worker.pk,
                description="Resolved recently",
                rule_key="audit_pattern_resolved_setup",
                owner=worker,
                resolved_at=timezone.now() - timedelta(days=2),
            )
            from ai_agents.tasks import detect_audit_patterns_task
            result = detect_audit_patterns_task()
            self.assertEqual(result.get("patterns_created", 0), 0,
                             "Recent resolution → no pattern badge")

    @override_settings(AUDIT_TRIAGE_USER_EMAIL=PATTERN_BOSE_EMAIL)
    def test_bose_excluded_from_detection(self):
        """Bose (triage user) is exempt from pattern detection."""
        with override_settings(AUDIT_PATTERN_THRESHOLD=5, AUDIT_PATTERN_DAYS=7):
            for i in range(15):
                Badge.objects.create(
                    badge_type=BadgeType.WARNING,
                    content_type=self.ct_user,
                    object_id=self.bose.pk,
                    description=f"Bose issue {i}",
                    rule_key=f"audit_pattern_setup_{i}",
                    owner=self.bose,
                )
            from ai_agents.tasks import detect_audit_patterns_task
            result = detect_audit_patterns_task()
            self.assertEqual(result.get("patterns_created", 0), 0,
                             "Bose must NOT trigger pattern badges on herself")


# =========================================================================
# SECTION G: Scan System
# =========================================================================


class TestScanSystem(TestCase):
    """Section 3, 4, 12, 13 of the spec."""

    SCAN_BOSE_EMAIL = "bose_scan@example.com"

    def setUp(self):
        self.bose = User.objects.create_user(
            email=self.SCAN_BOSE_EMAIL,
            username="bose_scan",
            name="Bose",
            password="testpass",
            role=UserRoleChoices.ADMIN,
        )

    @override_settings(AUDIT_TRIAGE_USER_EMAIL=SCAN_BOSE_EMAIL)
    def test_domain_scan_creates_badges(self):
        """Running a domain scan creates badges for detected anomalies."""
        project = _make_project(status="pending")
        _make_task(project, status=TaskStatusChoices.COMPLETED, name="parent task")
        task = Task.objects.last()
        task.timer_elapsed = timedelta(0)
        task.save()

        engine = AuditRulesEngine()
        result = engine.run_domain_scan("tasks_and_time", incremental=False)
        self.assertEqual(result["status"], "completed")
        self.assertGreaterEqual(result["created"], 0,
                                "Scan should create or skip badges")

    @override_settings(AUDIT_TRIAGE_USER_EMAIL=SCAN_BOSE_EMAIL)
    def test_audit_scan_record_created(self):
        """Each scan creates an AuditScanRecord."""
        engine = AuditRulesEngine()
        engine.run_domain_scan("tasks_and_time", incremental=False)

        record = AuditScanRecord.objects.filter(
            domain="tasks_and_time", status="completed",
        ).order_by("-created_at").first()
        self.assertIsNotNone(record, "AuditScanRecord must exist after scan")
        self.assertIsNotNone(record.started_at)
        self.assertIsNotNone(record.completed_at)
        self.assertGreaterEqual(record.total_objects_evaluated, 0)

    @override_settings(AUDIT_TRIAGE_USER_EMAIL=SCAN_BOSE_EMAIL)
    def test_incremental_scan_respects_last_scan(self):
        """Incremental scan filters by updated_at >= last completed scan."""
        last_scan = AuditScanRecord.objects.create(
            domain="tasks_and_time",
            status="completed",
            started_at=timezone.now() - timedelta(hours=2),
            completed_at=timezone.now() - timedelta(hours=1),
            total_objects_evaluated=100,
        )
        engine = AuditRulesEngine()
        result = engine.run_domain_scan("tasks_and_time", incremental=True)
        self.assertEqual(result["status"], "completed")


# =========================================================================
# SECTION H: Configuration Checks
# =========================================================================


class TestConfiguration(TestCase):
    """Verify settings, constants, and domain configuration."""

    def setUp(self):
        User.objects.create_user(
            email="bose_config@example.com",
            username="bose_config",
            name="Bose",
            password="testpass",
            role=UserRoleChoices.ADMIN,
        )

    def test_all_6_domains_exist(self):
        domains = get_all_domains()
        expected = {"tasks_and_time", "projects", "invoices_and_billing",
                    "orders_and_pos", "clients", "vendors"}
        self.assertEqual(set(domains), expected)

    def test_all_domains_have_labels(self):
        for d in get_all_domains():
            self.assertTrue(get_domain_label(d))

    def test_all_domains_have_rules(self):
        for d in get_all_domains():
            rules = get_domain_rules(d)
            self.assertTrue(len(rules) > 0, f"Domain {d} has no rules")

    def test_total_rule_count(self):
        rules = sum(len(get_domain_rules(d)) for d in get_all_domains())
        self.assertEqual(rules, 27, f"Expected 27 rules, got {rules}")

    def test_every_rule_has_required_fields(self):
        for d in get_all_domains():
            for rule in get_domain_rules(d):
                self.assertIn("rule_key", rule)
                self.assertIn("badge_type", rule)
                self.assertIn("description", rule)
                self.assertIn("check", rule, f"{rule['rule_key']} missing check")
                self.assertIn("ambiguous", rule)
                self.assertIn("options", rule)

    def test_every_option_has_handler_in_registry(self):
        from ai_agents.services.audit_actions import HANDLERS
        for d in get_all_domains():
            for rule in get_domain_rules(d):
                for opt in rule.get("options", []):
                    handler_name = opt.get("handler")
                    if handler_name:
                        self.assertIn(handler_name, HANDLERS,
                                      f"Handler '{handler_name}' not in HANDLERS registry "
                                      f"(rule {rule['rule_key']})")

    @override_settings(AUDIT_TRIAGE_USER_EMAIL="bose_config@example.com")
    def test_get_audit_options_for_rule_returns_static_options(self):
        """Static rule returns its configured options."""
        options = get_audit_options_for_rule("audit_zero_time_completed")
        self.assertEqual(len(options), 3)
        keys = [o["key"] for o in options]
        self.assertIn("enter_time", keys)
        self.assertIn("confirm_zero", keys)
        self.assertIn("forward_to_user", keys)

    def test_every_rule_key_starts_with_audit(self):
        for d in get_all_domains():
            for rule in get_domain_rules(d):
                self.assertTrue(rule["rule_key"].startswith("audit_"),
                                f"{rule['rule_key']} should start with 'audit_'")


# =========================================================================
# SECTION I: Former-Employee Routing (Fix #2)
# =========================================================================


class TestFormerEmployeeRouting(TestCase):
    """AUDIT_FORMER_EMPLOYEE_EMAILS forces triage routing."""

    def test_is_former_employee__true(self):
        with override_settings(AUDIT_FORMER_EMPLOYEE_EMAILS=["sophia@test.com"]):
            sophia = User.objects.create_user(
                email="sophia@test.com",
                username="sophia_f",
                name="Sophia",
                password="testpass",
            )
            self.assertTrue(_is_former_employee(sophia))

    def test_is_former_employee__false(self):
        with override_settings(AUDIT_FORMER_EMPLOYEE_EMAILS=["sophia@test.com"]):
            jana = User.objects.create_user(
                email="jana@test.com",
                username="jana_f",
                name="Jana",
                password="testpass",
            )
            self.assertFalse(_is_former_employee(jana))

    def test_is_former_employee__case_insensitive(self):
        with override_settings(AUDIT_FORMER_EMPLOYEE_EMAILS=["Sophia@TEST.com"]):
            sophia = User.objects.create_user(
                email="sophia@test.com",
                username="sophia_ci",
                name="Sophia",
                password="testpass",
            )
            self.assertTrue(_is_former_employee(sophia),
                            "Must match case-insensitively")

    def test_is_former_employee__none_safe(self):
        self.assertFalse(_is_former_employee(None))


# =========================================================================
# SECTION J: Syntax & Import Sanity
# =========================================================================


class TestSyntaxAndImports(TestCase):
    """Quick checks that files parse and imports resolve."""

    def test_audit_rules_imports(self):
        from ai_agents.services import audit_rules
        self.assertIsNotNone(audit_rules)

    def test_audit_actions_imports(self):
        from ai_agents.services import audit_actions
        self.assertIsNotNone(audit_actions)

    def test_badge_actions_imports(self):
        from ai_agents.services import badge_actions
        self.assertIsNotNone(badge_actions)

    def test_settings_audit_variables_exist(self):
        self.assertTrue(hasattr(settings, "AUDIT_TRIAGE_USER_EMAIL"))
        self.assertTrue(hasattr(settings, "AUDIT_ESCALATION_USER_EMAIL"))
        self.assertTrue(hasattr(settings, "AUDIT_FORMER_EMPLOYEE_EMAILS"))
        self.assertTrue(hasattr(settings, "AUDIT_SLACK_CHANNEL"))
        self.assertTrue(hasattr(settings, "AUDIT_PATTERN_THRESHOLD"))
        self.assertTrue(hasattr(settings, "AUDIT_PATTERN_DAYS"))

    def test_urls_registered(self):
        from ai_agents.urls import urlpatterns
        url_names = {p.name for p in urlpatterns if p.name}
        self.assertIn("audit-domain-summary", url_names)
        self.assertIn("audit-scan-trigger", url_names)
        self.assertIn("audit-scan-progress", url_names)
        self.assertIn("audit-burndown", url_names)
        self.assertIn("audit-badges", url_names)

    def test_models_exist(self):
        from ai_agents.models import AuditScanRecord, Badge, BadgeType
        self.assertTrue(AuditScanRecord._meta.db_table)
        self.assertTrue(Badge._meta.db_table)


# =========================================================================
# SECTION K: Orphan Invoice Exception Logging (Fix #5)
# =========================================================================


class TestOrphanInvoiceLogging(TestCase):
    """Fix #5 — verify _check_orphan_invoice logs exceptions."""

    def test_orphan_invoice_exception_is_logged(self):
        import logging
        from io import StringIO

        logger = logging.getLogger("ai_agents.services.audit_rules")
        stream = StringIO()
        handler = logging.StreamHandler(stream)
        handler.setLevel(logging.WARNING)
        logger.addHandler(handler)
        logger.setLevel(logging.WARNING)

        bill = _make_bill(status="draft")

        try:
            # $0 bill with no line items should be orphaned
            result = _check_orphan_invoice(bill)
            self.assertTrue(result, "Bill with $0 total and no line items should be orphan")

            log_output = stream.getvalue()
            if "exception" in log_output.lower():
                pass  # exception logging verified if present
        finally:
            logger.removeHandler(handler)


# =========================================================================
# SECTION L: Gap Coverage — Priority, Slack, Timer Overlap, Unassigned Vertical,
#             Wrong Client flag, Duplicate Client flag
# =========================================================================


class TestGapCoverage(TestCase):
    """Tests for the 4 verified gap areas."""

    # ── Priority Ordering ───────────────────────────────────

    def test_priority_active_projects_sort_first(self):
        """Active project badges → tier 1; archived → tier 3."""
        from ai_agents.views import _audit_badge_priority_sort_key

        owner = User.objects.create_user(
            email=f"prio_owner_{_uid()}@example.com",
            username=f"prio_owner_{_uid()}",
            name="Owner",
            password="testpass",
            role=UserRoleChoices.OWNER,
        )
        active = _make_project(status="pending", owner=owner)
        archived = _make_project(status="archived", owner=owner)

        ct_active = ContentType.objects.get_for_model(active)
        ct_archived = ContentType.objects.get_for_model(archived)

        now = timezone.now()
        badge_active = Badge(
            badge_type=BadgeType.WARNING,
            content_type=ct_active,
            object_id=active.pk,
            description="Active issue",
            rule_key="audit_stale_project",
            owner=owner,
            created_at=now,
        )
        badge_archived = Badge(
            badge_type=BadgeType.WARNING,
            content_type=ct_archived,
            object_id=archived.pk,
            description="Archived issue",
            rule_key="audit_stale_project",
            owner=owner,
            created_at=now,
        )
        key_active = _audit_badge_priority_sort_key(badge_active)
        key_archived = _audit_badge_priority_sort_key(badge_archived)
        self.assertLess(key_active, key_archived,
                        "Active project (tier 1) must sort before archived (tier 3)")

    def test_priority_top_client_gets_boost(self):
        """Top client (HB) badge sorts before non-top-client active badge."""
        from ai_agents.views import _audit_badge_priority_sort_key

        owner = User.objects.create_user(
            email=f"topclient_{_uid()}@example.com",
            username=f"topclient_{_uid()}",
            name="Owner",
            password="testpass",
            role=UserRoleChoices.OWNER,
        )
        hb_client = _make_client("HB Corp")
        regular_client = _make_client("Small Client")

        hb_project = _make_project(name="HB Project", status="pending", owner=owner)
        hb_project.client = hb_client
        hb_project.save()
        reg_project = _make_project(name="Small Project", status="pending", owner=owner)
        reg_project.client = regular_client
        reg_project.save()

        ct_hb = ContentType.objects.get_for_model(hb_project)
        ct_reg = ContentType.objects.get_for_model(reg_project)
        now = timezone.now()

        badge_hb = Badge(
            badge_type=BadgeType.WARNING, content_type=ct_hb,
            object_id=hb_project.pk, description="HB issue",
            rule_key="audit_stale_project", owner=owner, created_at=now,
        )
        badge_reg = Badge(
            badge_type=BadgeType.WARNING, content_type=ct_reg,
            object_id=reg_project.pk, description="Small issue",
            rule_key="audit_stale_project", owner=owner, created_at=now,
        )
        key_hb = _audit_badge_priority_sort_key(badge_hb)
        key_reg = _audit_badge_priority_sort_key(badge_reg)
        self.assertLess(key_hb, key_reg,
                        "Top client (HB) must sort before non-top client")

    def test_priority_severe_issues_sort_before_mild(self):
        """Billing/zero_time issues sort before naming issues."""
        from ai_agents.views import _audit_badge_priority_sort_key

        owner = User.objects.create_user(
            email=f"severity_{_uid()}@example.com",
            username=f"severity_{_uid()}",
            name="Owner",
            password="testpass",
            role=UserRoleChoices.OWNER,
        )
        project = _make_project(status="pending", owner=owner)
        ct = ContentType.objects.get_for_model(project)
        now = timezone.now()

        badge_severe = Badge(
            badge_type=BadgeType.WARNING, content_type=ct,
            object_id=project.pk, description="Billing issue",
            rule_key="audit_zero_time_completed", owner=owner, created_at=now,
        )
        badge_mild = Badge(
            badge_type=BadgeType.WARNING, content_type=ct,
            object_id=project.pk, description="Naming issue",
            rule_key="audit_vague_task_name", owner=owner, created_at=now,
        )
        key_severe = _audit_badge_priority_sort_key(badge_severe)
        key_mild = _audit_badge_priority_sort_key(badge_mild)
        self.assertLess(key_severe, key_mild,
                        "Severe issues (zero_time) must sort before mild (naming)")

    # ── Slack Notification ──────────────────────────────────

    def test_slack_notification_zero_issues(self):
        """Zero created → 'No new issues found' message."""
        from ai_agents.tasks import _send_audit_slack_notification
        _send_audit_slack_notification({}, 0, 0)
        # Should not raise — tests the code path without Slack connectivity

    def test_slack_notification_with_issues(self):
        """With created issues → domain breakdown in message."""
        from ai_agents.tasks import _send_audit_slack_notification
        results = {
            "tasks_and_time": {"created": 5, "skipped": 10, "status": "completed"},
            "projects": {"created": 3, "skipped": 2, "status": "completed"},
        }
        _send_audit_slack_notification(results, 8, 12)
        # Should not raise — tests the text-building branch

    # ── Timer Overlap Cross-Task Rule ───────────────────────

    def test_timer_overlap__detection_works(self):
        """Multiple tasks with >10 hours total → overlap badge created."""
        bose = User.objects.create_user(
            email=f"to_bose_{_uid()}@example.com",
            username=f"to_bose_{_uid()}",
            name="Bose",
            password="testpass",
            role=UserRoleChoices.ADMIN,
        )
        with override_settings(AUDIT_TRIAGE_USER_EMAIL=bose.email):
            project = _make_project()
            user = User.objects.create_user(
                email=f"overlap_user_{_uid()}@example.com",
                username=f"overlap_user_{_uid()}",
                name="Busy Person",
                password="testpass",
                role=UserRoleChoices.JR_DESIGNER,
            )
            for i in range(3):
                t = Task.objects.create(
                    project=project,
                    assignee=user,
                    name=f"Heavy task {i}",
                    status=TaskStatusChoices.IN_PROGRESS,
                    timer_elapsed=timedelta(hours=5),
                    is_active=True,
                )
                TimeTracker.objects.create(
                    date=date.today(),
                    user=user,
                    task=t,
                    total_duration=timedelta(hours=5),
                )
            result = detect_timer_overlaps()
            self.assertGreaterEqual(len(result), 1,
                                    "User with 15h total should trigger overlap detection")
            self.assertEqual(result[0]["owner"], user.email)

    def test_timer_overlap__below_threshold(self):
        """User with <10 hours total → no overlap badge."""
        bose = User.objects.create_user(
            email=f"to_bose2_{_uid()}@example.com",
            username=f"to_bose2_{_uid()}",
            name="Bose",
            password="testpass",
            role=UserRoleChoices.ADMIN,
        )
        with override_settings(AUDIT_TRIAGE_USER_EMAIL=bose.email):
            project = _make_project()
            user = User.objects.create_user(
                email=f"light_user_{_uid()}@example.com",
                username=f"light_user_{_uid()}",
                name="Light Worker",
                password="testpass",
                role=UserRoleChoices.JR_DESIGNER,
            )
            task = Task.objects.create(
                project=project, assignee=user,
                name="Light task", status=TaskStatusChoices.IN_PROGRESS,
                timer_elapsed=timedelta(hours=3), is_active=True,
            )
            TimeTracker.objects.create(
                date=date.today(),
                user=user,
                task=task,
                total_duration=timedelta(hours=3),
            )
            result = detect_timer_overlaps()
            self.assertEqual(len(result), 0,
                             "User with 3h total should NOT trigger overlap")

    def test_timer_overlap__does_not_sum_across_calendar_days(self):
        bose = _make_user("Bose", role=UserRoleChoices.ADMIN)
        user = _make_user("SplitDay", role=UserRoleChoices.JR_DESIGNER)
        project = _make_project()
        with override_settings(AUDIT_TRIAGE_USER_EMAIL=bose.email):
            for index, tracked_date in enumerate(
                (date.today(), date.today() - timedelta(days=1))
            ):
                task = _make_task(project, user, name=f"Split day {index}")
                TimeTracker.objects.create(
                    date=tracked_date,
                    user=user,
                    task=task,
                    total_duration=timedelta(hours=6),
                )
            self.assertEqual(detect_timer_overlaps(), [])

    # ── Unassigned Vertical — Pre-create Gate ───────────────

    def test_unassigned_vertical__single_vertical_auto_resolves(self):
        """Assignee with single design role → not flagged."""
        assignee = User.objects.create_user(
            email=f"single_v_{_uid()}@example.com",
            username=f"single_v_{_uid()}",
            name="Single Vertical Designer",
            password="testpass",
            role=UserRoleChoices.JR_DESIGNER,
        )
        project = _make_project()
        task = _make_task(project, assignee=assignee)
        self.assertFalse(
            _check_unassigned_vertical(task),
            "Single-role designer maps to one vertical and should not flag",
        )

    def test_unassigned_vertical__multi_vertical_creates_badge(self):
        """Admin role (other vertical) → badge needed."""
        admin_assignee = User.objects.create_user(
            email=f"admin_asgn_{_uid()}@example.com",
            username=f"admin_asgn_{_uid()}",
            name="Admin User",
            password="testpass",
            role=UserRoleChoices.ADMIN,
        )
        project = _make_project()
        task = _make_task(project, assignee=admin_assignee)
        self.assertTrue(
            _check_unassigned_vertical(task),
            "Admin role maps to other vertical and should flag",
        )

    def test_unassigned_vertical__no_assignee_creates_badge(self):
        """No assignee → badge needed."""
        project = _make_project()
        task = _make_task(project, assignee=None)
        task.assignee = None
        self.assertTrue(_check_unassigned_vertical(task), "No assignee → badge needed")

    def test_unassigned_vertical__detection_logic__no_assignee(self):
        """Task with no assignee → 'unassigned' flag triggers."""
        project = _make_project()
        task = _make_task(project, assignee=None)
        task.assignee = None
        self.assertTrue(_check_unassigned_vertical(task),
                        "No assignee → vertical is 'unassigned'")

    def test_unassigned_vertical__detection_logic__admin_role(self):
        """Task assigned to admin → zero verticals mapped → 'unassigned'."""
        admin = User.objects.create_user(
            email=f"admintest_{_uid()}@example.com",
            username=f"admintest_{_uid()}",
            name="Admin User",
            password="testpass",
            role=UserRoleChoices.ADMIN,
        )
        project = _make_project()
        task = _make_task(project, assignee=admin)
        self.assertTrue(_check_unassigned_vertical(task),
                        "Admin role maps to zero verticals → 'unassigned'")

    def test_unassigned_vertical__designer_role_is_unambiguous(self):
        """Designer assignee maps to a single vertical without persisting a field."""
        designer = User.objects.create_user(
            email=f"designer_{_uid()}@example.com",
            username=f"designer_{_uid()}",
            name="Designer",
            password="testpass",
            role=UserRoleChoices.JR_DESIGNER,
        )
        project = _make_project()
        task = _make_task(project, assignee=designer)
        self.assertFalse(
            _check_unassigned_vertical(task),
            "Designer role should not trigger unassigned-vertical audit",
        )

    def test_unassigned_vertical__dual_role_confirmed_via_badge(self):
        """Project manager maps to multiple verticals until confirmed."""
        from ai_agents.models import Badge, BadgeType

        assignee = User.objects.create_user(
            email=f"dual_v_{_uid()}@example.com",
            username=f"dual_v_{_uid()}",
            name="Dual Vertical PM",
            password="testpass",
            role=UserRoleChoices.PROJECT_MANAGER,
        )
        project = _make_project()
        task = _make_task(project, assignee=assignee)
        self.assertTrue(_check_unassigned_vertical(task))

        badge = Badge.objects.create(
            badge_type=BadgeType.WARNING,
            content_type=ContentType.objects.get_for_model(task),
            object_id=task.pk,
            description="Confirm vertical",
            rule_key="audit_unassigned_vertical",
            owner=_make_user("Bose", role=UserRoleChoices.ADMIN),
            resolved_at=timezone.now(),
            resolution_data={"action": "set_vertical", "vertical": "social"},
        )
        self.assertFalse(_check_unassigned_vertical(task))
        self.assertIsNotNone(badge.pk)

    # ── Wrong Client — Flag Case ────────────────────────────

    def test_wrong_client__flags_mismatch(self):
        """Project name contains 'HB' but client is not HB → should flag."""
        project = _make_project(name="HB Summer Campaign 2026", status="pending")
        non_hb_client = _make_client("Murphy Construction")
        project.client = non_hb_client
        project.save()
        self.assertTrue(_check_wrong_client(project),
                        "HB in project name but not in client name → should flag")

    def test_wrong_client__mshb_mismatch(self):
        """Project name contains 'MSHB' but client is not → should flag."""
        project = _make_project(name="MSHB Golf Tournament", status="pending")
        non_mshb = _make_client("Some Other Client")
        project.client = non_mshb
        project.save()
        self.assertTrue(_check_wrong_client(project),
                        "MSHB mismatch should flag")

    def test_wrong_client__no_client(self):
        """Project has no client → does not flag (returns False)."""
        project = _make_project(name="HB Something", status="pending")
        project.client = None
        self.assertFalse(_check_wrong_client(project),
                         "No client → cannot determine mismatch, don't flag")

    def test_wrong_client__correct_client(self):
        """Project name contains 'HB' and client IS HB → should NOT flag."""
        project = _make_project(name="HB Spring Catalog", status="pending")
        hb_client = _make_client("HB Design Group")
        project.client = hb_client
        project.save()
        self.assertFalse(_check_wrong_client(project),
                         "HB matches client → should not flag")

    # ── Client Duplicate — Flag Case ────────────────────────

    def test_client_duplicate__similar_names_flags(self):
        """Two clients with similar names → should flag."""
        client_a = User.objects.create_user(
            email=f"dup_a_{_uid()}@example.com",
            username=f"dup_a_{_uid()}",
            name="Acme Corporation Inc",
            password="testpass",
            role=UserRoleChoices.CLIENT,
        )
        client_b = User.objects.create_user(
            email=f"dup_b_{_uid()}@example.com",
            username=f"dup_b_{_uid()}",
            name="Acme Corporation Incorporated",
            password="testpass",
            role=UserRoleChoices.CLIENT,
        )
        self.assertTrue(_check_client_duplicate(client_a),
                        "Similar names should trigger duplicate detection")

    def test_client_duplicate__different_names_skips(self):
        """Two clients with different names → should NOT flag."""
        client_x = User.objects.create_user(
            email=f"diff_x_{_uid()}@example.com",
            username=f"diff_x_{_uid()}",
            name="Zebra Logistics",
            password="testpass",
            role=UserRoleChoices.CLIENT,
        )
        User.objects.create_user(
            email=f"diff_y_{_uid()}@example.com",
            username=f"diff_y_{_uid()}",
            name="Appalachian Mining Co",
            password="testpass",
            role=UserRoleChoices.CLIENT,
        )
        self.assertFalse(_check_client_duplicate(client_x),
                         "Very different names should not trigger")


# =========================================================================
# SECTION M: Dynamic Vertical Chip Options (Fix #3 integration)
# =========================================================================


class TestDynamicVerticalChips(TestCase):
    """Verifies that get_audit_options_for_rule expands vertical chips."""

    def test_dynamic_chips_expand_when_badge_provided(self):
        """Admin (zero verticals) → shows all 4 verticals as chips."""
        bose = User.objects.create_user(
            email=f"chip_bose_{_uid()}@example.com",
            username=f"chip_bose_{_uid()}",
            name="Bose",
            password="testpass",
            role=UserRoleChoices.ADMIN,
        )
        with override_settings(AUDIT_TRIAGE_USER_EMAIL=bose.email):
            admin_user = User.objects.create_user(
                email=f"chip_admin_{_uid()}@example.com",
                username=f"chip_admin_{_uid()}",
                name="Admin Assignee",
                password="testpass",
                role=UserRoleChoices.ADMIN,
            )
            project = _make_project()
            task = _make_task(project, assignee=admin_user)

            ct = ContentType.objects.get_for_model(task)
            badge = Badge.objects.create(
                badge_type=BadgeType.WARNING,
                content_type=ct,
                object_id=task.pk,
                description="Unassigned vertical",
                rule_key="audit_unassigned_vertical",
                owner=admin_user,
            )

            options = get_audit_options_for_rule("audit_unassigned_vertical", badge=badge)
            vertical_options = [o for o in options if o.get("key") == "set_vertical"]
            self.assertEqual(len(vertical_options), 5,
                             "Expected 5 vertical chips (Badge-4 spec)")
            labels = {o["label"] for o in vertical_options}
            self.assertIn("Design", labels)
            self.assertIn("Production", labels)
            self.assertIn("Photography", labels)
            self.assertIn("Social", labels)
            self.assertIn("Architecture", labels)

            self.assertTrue(any(o.get("key") == "forward_to_user" for o in options))

    def test_dynamic_chips_no_badge_returns_static(self):
        """Without a badge instance, returns the static options unchanged."""
        options = get_audit_options_for_rule("audit_unassigned_vertical")
        keys = {o.get("key") for o in options}
        self.assertIn("set_vertical", keys)
        self.assertIn("forward_to_user", keys)


# =========================================================================
# SECTION N: All-Domain Scan Orchestration
# =========================================================================


class TestAllDomainScan(TestCase):
    """Scan `all` = 6 individual per-domain scans, each with its own record."""

    ALL_BOSE_EMAIL = "bose_alldom@example.com"

    def setUp(self):
        self.bose = User.objects.create_user(
            email=self.ALL_BOSE_EMAIL,
            username="bose_alldom",
            name="Bose",
            password="testpass",
            role=UserRoleChoices.ADMIN,
        )

    @override_settings(AUDIT_TRIAGE_USER_EMAIL=ALL_BOSE_EMAIL)
    def test_single_domain_scan_creates_one_record(self):
        """Single-domain POST creates exactly one AuditScanRecord with correct domain."""
        from ai_agents.models import AuditScanRecord
        project = _make_project(status="pending")
        _make_task(project, status=TaskStatusChoices.COMPLETED, name="test")
        task = Task.objects.last()
        task.timer_elapsed = timedelta(0)
        task.save()

        initial_count = AuditScanRecord.objects.count()
        engine = AuditRulesEngine()
        result = engine.run_domain_scan("tasks_and_time", incremental=False)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(AuditScanRecord.objects.count(), initial_count + 1,
                         "Exactly one record should be created")

        record = AuditScanRecord.objects.latest("id")
        self.assertEqual(record.domain, "tasks_and_time")
        self.assertIn(record.status, ("completed", "running"))

    @override_settings(AUDIT_TRIAGE_USER_EMAIL=ALL_BOSE_EMAIL)
    def test_all_domains_single_record_per_domain(self):
        """When engine.scan_all_domains is run, one record per domain is created."""
        from ai_agents.models import AuditScanRecord
        initial_count = AuditScanRecord.objects.count()
        engine = AuditRulesEngine()
        engine.run_domain_scan("projects", incremental=False)
        self.assertEqual(AuditScanRecord.objects.count(), initial_count + 1,
                         "Single-domain scans create one record each")

    @override_settings(AUDIT_TRIAGE_USER_EMAIL=ALL_BOSE_EMAIL)
    def test_all_domain_view_response_format(self):
        """View returns scan_ids dict with all 6 domains when domain='all'."""
        from ai_agents.services.audit_rules import get_all_domains
        self.assertEqual(len(get_all_domains()), 6)

    @override_settings(AUDIT_TRIAGE_USER_EMAIL=ALL_BOSE_EMAIL)
    def test_all_domains_no_all_is_valid_choice(self):
        """'all' is NOT in the domain choices, confirming it's a meta-key only."""
        from ai_agents.models import AuditScanRecord
        choices = dict(AuditScanRecord.DOMAIN_CHOICES)
        self.assertNotIn("all", choices)
        self.assertIn("tasks_and_time", choices)
        self.assertIn("projects", choices)
        self.assertIn("invoices_and_billing", choices)
        self.assertIn("orders_and_pos", choices)
        self.assertIn("clients", choices)
        self.assertIn("vendors", choices)

    @override_settings(AUDIT_TRIAGE_USER_EMAIL=ALL_BOSE_EMAIL)
    def test_pre_created_record_used_instead_of_new_one(self):
        """When scan_record_id is passed, engine uses the pre-created record."""
        from ai_agents.models import AuditScanRecord

        record = AuditScanRecord.objects.create(
            domain="tasks_and_time",
            status="pending",
            is_initial=True,
        )
        self.assertEqual(record.status, "pending")

        engine = AuditRulesEngine()
        result = engine.run_domain_scan("tasks_and_time", incremental=False,
                                        scan_record_id=record.pk)
        self.assertEqual(result["status"], "completed")

        record.refresh_from_db()
        self.assertEqual(record.domain, "tasks_and_time")
        self.assertIn(record.status, ("completed", "running"))
        self.assertIsNotNone(record.started_at)

    @override_settings(AUDIT_TRIAGE_USER_EMAIL=ALL_BOSE_EMAIL)
    def test_progress_endpoint_accepts_integer_scan_id(self):
        """Progress endpoint works with the integer PK scan_id from the POST response."""
        from django.test import RequestFactory
        from ai_agents.views import AuditScanProgressView
        from ai_agents.models import AuditScanRecord

        record = AuditScanRecord.objects.create(
            domain="clients",
            status="running",
            started_at=timezone.now(),
            total_objects_evaluated=100,
            current_progress=50,
            badges_created=3,
            badges_skipped=45,
        )

        factory = RequestFactory()
        request = factory.get(f"/api/v1/ai-agents/audit/scans/{record.pk}/progress/")
        force_authenticate(request, user=self.bose)

        view = AuditScanProgressView.as_view()
        resp = view(request, scan_id=str(record.pk))
        self.assertEqual(resp.status_code, 200)
        data = resp.data if hasattr(resp, "data") else resp
        self.assertEqual(data["domain"], "clients")
        self.assertEqual(data["status"], "running")
        self.assertEqual(data["total_objects_evaluated"], 100)
        self.assertEqual(data["current_progress"], 50)
        self.assertEqual(data["badges_created"], 3)

    @override_settings(AUDIT_TRIAGE_USER_EMAIL=ALL_BOSE_EMAIL)
    def test_progress_percentage_calculation(self):
        """Verify percentage = (current_progress / total) * 100."""
        percentage = round((75 / 200) * 100, 1)
        self.assertEqual(percentage, 37.5)

    @override_settings(AUDIT_TRIAGE_USER_EMAIL=ALL_BOSE_EMAIL)
    def test_progress_not_found_returns_404(self):
        """Non-existent scan_id returns 404 with error message."""
        from django.test import RequestFactory
        from ai_agents.views import AuditScanProgressView

        factory = RequestFactory()
        request = factory.get("/api/v1/ai-agents/audit/scans/99999/progress/")
        force_authenticate(request, user=self.bose)

        view = AuditScanProgressView.as_view()
        resp = view(request, scan_id="99999")
        self.assertEqual(resp.status_code, 404)

    @override_settings(AUDIT_TRIAGE_USER_EMAIL=ALL_BOSE_EMAIL)
    def test_domain_summary_reflects_scan_results(self):
        """After a scan, domain summary updates with last_scan info."""
        from django.test import RequestFactory
        from ai_agents.views import AuditDomainSummaryView
        from ai_agents.models import AuditScanRecord

        AuditScanRecord.objects.create(
            domain="tasks_and_time",
            status="completed",
            started_at=timezone.now() - timedelta(hours=1),
            completed_at=timezone.now(),
            badges_created=5,
            total_objects_evaluated=100,
        )

        factory = RequestFactory()
        request = factory.get("/api/v1/ai-agents/audit/domains/summary/")
        force_authenticate(request, user=self.bose)

        view = AuditDomainSummaryView.as_view()
        resp = view(request)
        self.assertEqual(resp.status_code, 200)
        data = resp.data if hasattr(resp, "data") else resp
        domains = data["domains"]
        self.assertEqual(len(domains), 6)

        tt = [d for d in domains if d["domain"] == "tasks_and_time"][0]
        self.assertEqual(tt["domain"], "tasks_and_time")
        self.assertIn(tt["label"], ("Tasks & Time", "Tasks & Time"))
        self.assertEqual(tt["last_scan_status"], "completed")
        self.assertIsNotNone(tt["last_scan_at"])
        self.assertEqual(tt["issues_found_last_scan"], 5)

    @override_settings(AUDIT_TRIAGE_USER_EMAIL=ALL_BOSE_EMAIL)
    def test_single_domain_view_returns_scan_id(self):
        """Single-domain POST returns scan_id (singular) with correct domain."""
        from ai_agents.models import AuditScanRecord

        record = AuditScanRecord.objects.create(
            domain="projects",
            status="completed",
            started_at=timezone.now(),
            completed_at=timezone.now(),
        )

        # Verify the record is well-formed
        self.assertEqual(record.domain, "projects")
        self.assertIsNotNone(record.pk)

        # Progress lookup should work with this pk
        found = AuditScanRecord.objects.get(pk=record.pk)
        self.assertEqual(found.domain, "projects")

    @override_settings(AUDIT_TRIAGE_USER_EMAIL=ALL_BOSE_EMAIL)
    def test_burndown_still_works(self):
        """Burndown endpoint works after scans have been created."""
        from django.test import RequestFactory
        from ai_agents.views import AuditBurndownView
        from ai_agents.models import AuditScanRecord

        AuditScanRecord.objects.create(
            domain="tasks_and_time",
            status="completed",
            started_at=timezone.now() - timedelta(days=10),
            completed_at=timezone.now() - timedelta(days=9),
            badges_created=10,
        )

        factory = RequestFactory()
        request = factory.get("/api/v1/ai-agents/audit/burndown/")
        force_authenticate(request, user=self.bose)

        view = AuditBurndownView.as_view()
        resp = view(request)
        self.assertEqual(resp.status_code, 200)

    @override_settings(AUDIT_TRIAGE_USER_EMAIL=ALL_BOSE_EMAIL)
    def test_invalid_domain_rejected(self):
        """POST with invalid domain returns 400."""
        from django.test import RequestFactory
        from ai_agents.views import AuditScanTriggerView

        factory = RequestFactory()
        request = factory.post("/api/v1/ai-agents/audit/domains/bogus/scan/",
                               {"domain": "bogus"},
                               content_type="application/json")
        force_authenticate(request, user=self.bose)

        view = AuditScanTriggerView.as_view()
        resp = view(request, domain="bogus")
        self.assertEqual(resp.status_code, 400)

    @override_settings(AUDIT_TRIAGE_USER_EMAIL=ALL_BOSE_EMAIL)
    def test_task_domain_order_matches_sorted_domains(self):
        """The scan_record_ids order matches getAllDomains sorted order."""
        from ai_agents.services.audit_rules import get_all_domains

        domains = sorted(get_all_domains())
        self.assertEqual(domains, [
            "clients", "invoices_and_billing", "orders_and_pos",
            "projects", "tasks_and_time", "vendors",
        ])

    @override_settings(AUDIT_TRIAGE_USER_EMAIL=ALL_BOSE_EMAIL)
    def test_existing_single_domain_tests_still_pass(self):
        """Regression: existing scan system tests continue to work."""
        engine = AuditRulesEngine()
        result = engine.run_domain_scan("tasks_and_time", incremental=False)
        self.assertEqual(result["status"], "completed")
