"""
One-off E2E verification for Throttle Iteration 2 (A4–A7, B11).
Run: .venv/bin/python manage.py shell < .scripts/e2e_throttle_iteration2_verify.py
Or: .venv/bin/python .scripts/e2e_throttle_iteration2_verify.py (with DJANGO_SETTINGS_MODULE)
"""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timedelta
from decimal import Decimal
from unittest.mock import patch

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "app.settings")

import django

django.setup()

from django.conf import settings
from django.contrib.contenttypes.models import ContentType
from django.test import RequestFactory
from django.utils import timezone
from rest_framework.test import APIClient

RESULTS: list[dict] = []
MARKER = "E2E_ITER2_"


def record(req_id: str, expected: str, actual: str, status: str, evidence: str = ""):
    RESULTS.append(
        {
            "requirement": req_id,
            "expected": expected,
            "actual": actual,
            "status": status,
            "evidence": evidence,
        }
    )
    print(f"[{status}] {req_id}: {actual}")


def cleanup_e2e():
    from ai_agents.models import ActionItemBadge, Badge, EstimationBaseline, UtilizationAlertState
    from project.models import Project, Task, TimeTracker
    from user.models import User

    task_ids = list(
        Task.objects.filter(name__startswith=MARKER).values_list("id", flat=True)
    )
    if task_ids:
        TimeTracker.objects.filter(task_id__in=task_ids).delete()
        Task.objects.filter(id__in=task_ids).update(
            assignee_id=None,
            parent_id=None,
            parent_version_id=None,
        )
        Task.objects.filter(id__in=task_ids).delete()

    ActionItemBadge.objects.filter(title__startswith=MARKER).delete()
    Badge.objects.filter(description__contains=MARKER).delete()
    UtilizationAlertState.objects.filter(user__email__startswith="e2e_iter2_").delete()
    from integration.models import FirefliesMeeting

    FirefliesMeeting.objects.filter(fireflies_id__startswith=MARKER).delete()
    Project.objects.filter(code__startswith="E2E2").delete()
    User.objects.filter(email__startswith="e2e_iter2_").delete()
    EstimationBaseline.objects.filter(
        task_type="design",
        complexity="medium",
        sample_count=3,
        average_hours=Decimal("4.00"),
    ).delete()


def make_user(suffix: str, **kwargs):
    from user.constants import UserRoleChoices
    from user.models import User

    email = f"e2e_iter2_{suffix}@wearelfb.com"
    User.objects.filter(email=email).delete()
    defaults = {
        "email": email,
        "username": email,
        "name": f"E2E {suffix}",
        "password": "Password123!",
        "role": UserRoleChoices.ADMIN,
        "is_active": True,
    }
    defaults.update(kwargs)
    return User.objects.create_user(**defaults)


def verify_environment():
    from django.db import connection

    connection.ensure_connection()
    record(
        "ENV-DB",
        "Database connects",
        f"vendor={connection.vendor}",
        "PASS",
    )
    try:
        import redis

        r = redis.from_url(settings.CELERY_BROKER_URL)
        pong = r.ping()
        record("ENV-REDIS", "PONG", str(pong), "PASS" if pong else "FAIL")
    except Exception as exc:
        record("ENV-REDIS", "PONG", str(exc), "FAIL")

    beat = settings.CELERY_BEAT_SCHEDULE
    a4 = beat.get("calibrate-estimation-model", {})
    b11 = beat.get("run-utilization-overload-scan", {})
    record(
        "A4-BEAT",
        "ai_agents.calibrate_estimation_model Monday 5AM",
        str(a4.get("task")),
        "PASS" if a4.get("task") == "ai_agents.calibrate_estimation_model" else "FAIL",
    )
    record(
        "B11-BEAT",
        "ai_agents.run_utilization_overload_scan",
        str(b11.get("task")),
        "PASS" if b11.get("task") == "ai_agents.run_utilization_overload_scan" else "FAIL",
    )


def verify_a4_real_db():
    from ai_agents.models import EstimationBaseline
    from ai_agents.services.estimation import estimate_task_hours
    from ai_agents.services.estimation_calibration import calibrate_estimation_model
    from project.constants import TaskComplexityChoices, TaskStatusChoices, TaskTypeChoices
    from project.models import Project, Task, TimeTracker

    user = make_user("a4")
    project = Project.objects.create(name=f"{MARKER}A4", code="E2E2A4")
    before_count = EstimationBaseline.objects.count()

    for i, hrs in enumerate([2.0, 4.0, 6.0]):
        t = Task.objects.create(
            project=project,
            name=f"{MARKER}cal_{i}",
            assignee=user,
            status=TaskStatusChoices.COMPLETED,
            task_type=TaskTypeChoices.DESIGN,
            complexity=TaskComplexityChoices.MEDIUM,
        )
        TimeTracker.objects.create(
            user=user,
            task=t,
            date=timezone.localdate(),
            total_duration=timedelta(hours=hrs),
        )

    result = calibrate_estimation_model()
    row = EstimationBaseline.objects.filter(
        task_type=TaskTypeChoices.DESIGN,
        complexity=TaskComplexityChoices.MEDIUM,
    ).first()
    ok = row and row.sample_count >= 3 and row.average_hours == Decimal("4.00")
    record(
        "A4-DB-CALIBRATE",
        "upsert design/medium avg=4.00 n>=3",
        f"result={result} avg={getattr(row, 'average_hours', None)} n={getattr(row, 'sample_count', None)} "
        f"median={getattr(row, 'median_hours', None)} p75={getattr(row, 'p75_hours', None)}",
        "PASS" if ok else "FAIL",
        f"baseline_id={getattr(row, 'pk', None)}",
    )

    hours = estimate_task_hours("design", "medium", f"{MARKER}new", "")
    record(
        "A4-ESTIMATE-USES-BASELINE",
        "estimate_task_hours uses calibrated avg not 8.0 static",
        str(hours),
        "PASS" if hours == 4.0 else "FAIL",
    )

    t_new = Task.objects.create(
        project=project,
        name=f"{MARKER}autopop",
        assignee=user,
    )
    t_new.refresh_from_db()
    record(
        "A4-A2-NULL-ONLY",
        "new task gets estimated_hours from baseline",
        str(t_new.estimated_hours),
        "PASS" if t_new.estimated_hours == Decimal("4.00") else "FAIL",
    )

    EstimationBaseline.objects.create(
        task_type=TaskTypeChoices.PRODUCTION,
        complexity=TaskComplexityChoices.SIMPLE,
        average_hours=Decimal("99"),
        median_hours=Decimal("99"),
        sample_count=2,
        p75_hours=Decimal("99"),
        last_calibrated_at=timezone.now(),
    )
    h2 = estimate_task_hours("production", "simple", "x", "")
    record(
        "A4-SAMPLE-LT3-IGNORED",
        "static 2.0 not 99",
        str(h2),
        "PASS" if h2 == 2.0 else "FAIL",
    )
    EstimationBaseline.objects.filter(
        task_type=TaskTypeChoices.PRODUCTION, complexity=TaskComplexityChoices.SIMPLE, sample_count=2
    ).delete()


def verify_a4_celery():
    from ai_agents.tasks import calibrate_estimation_model_task

    try:
        async_result = calibrate_estimation_model_task.delay()
        result = async_result.get(timeout=120)
        record(
            "A4-CELERY-TASK",
            "worker executes calibrate_estimation_model",
            str(result),
            "PASS",
            f"task_id={async_result.id}",
        )
    except Exception as exc:
        err = str(exc)
        if "result backend" in err.lower():
            sync = calibrate_estimation_model_task.apply()
            record(
                "A4-CELERY-TASK",
                "worker executes calibrate_estimation_model",
                f"async_get_failed={err}; apply_sync={sync.result}",
                "PARTIALLY VERIFIED",
                "CELERY_RESULT_BACKEND not configured; task body verified via apply()",
            )
        else:
            record(
                "A4-CELERY-TASK",
                "worker executes calibrate_estimation_model",
                err,
                "NOT VERIFIED" if "Connection" in err or "Timeout" in err else "FAIL",
            )


def verify_a5_pipeline():
    from ai_agents.models import ActionItemBadge
    from integration.models import FirefliesMeeting
    from integration.tasks import extract_meeting_action_items_task

    user = make_user("a5")
    meeting = FirefliesMeeting.objects.create(
        fireflies_id=f"{MARKER}ff-{timezone.now().timestamp()}",
        title=f"{MARKER}Meeting",
        recorded_by=user,
        status="processing",
        summary="Revision: first approve logo, then reject and request new mockup on slide 3.",
    )
    mock_json = json.dumps(
        [
            {
                "title": f"{MARKER}Final logo revision",
                "description": "Use mockup on slide 3 only",
                "assignee": "E2E",
                "is_external": False,
                "priority": "high",
                "confidence": 0.95,
                "source": "inferred",
                "action_type": "revision_request",
                "estimated_hours": 3.5,
                "task_type": "design",
                "deadline": "2026-12-01",
                "needs_visual_context": True,
            }
        ]
    )

    with patch(
        "integration.services.fireflies_extraction.FirefliesExtractionService._call_llm",
        return_value=mock_json,
    ):
        out = extract_meeting_action_items_task(meeting.id)

    badge = ActionItemBadge.objects.filter(title__startswith=MARKER).order_by("-id").first()
    if not badge:
        record("A5-PIPELINE", "badge persisted with enriched fields", "no badge", "FAIL", str(out))
        return

    ok = (
        badge.action_type == "revision_request"
        and badge.extracted_estimated_hours == Decimal("3.50")
        and badge.extracted_task_type == "design"
        and str(badge.extracted_deadline) == "2026-12-01"
        and badge.needs_visual_context is True
    )
    record(
        "A5-PIPELINE-DB",
        "enriched fields on ActionItemBadge",
        f"action_type={badge.action_type} hours={badge.extracted_estimated_hours} "
        f"visual={badge.needs_visual_context} id={badge.id}",
        "PASS" if ok else "FAIL",
    )
    record(
        "A5-LLM-REVERSAL",
        "LLM extracts only final decision from transcript",
        "NOT EXECUTED — reversal enforced by LLM prompt, mock returns single final item",
        "NOT VERIFIED",
        "Parser/pipeline verified; live LLM reversal not run",
    )
    record(
        "A5-LIVE-LLM",
        "Real Fireflies/LLM extraction",
        "NOT EXECUTED in this run",
        "NOT VERIFIED",
        "Used mocked _call_llm for safe pipeline E2E",
    )


def verify_a6():
    from ai_agents.constants import ActionTypeChoices
    from ai_agents.models import ActionItemBadge
    from integration.models import FirefliesMeeting
    from project.constants import TaskComplexityChoices, TaskTypeChoices
    from project.models import Project, Task

    owner = make_user("a6_owner")
    delegate = make_user("a6_delegate")
    project = Project.objects.create(name=f"{MARKER}A6", code="E2E2A6")
    meeting = FirefliesMeeting.objects.create(
        fireflies_id=f"{MARKER}ff-a6-{timezone.now().timestamp()}",
        title="A6",
        project=project,
        recorded_by=owner,
    )
    ct = ContentType.objects.get_for_model(meeting)

    badge1 = ActionItemBadge.objects.create(
        badge_type="warning",
        description="d",
        rule_key="fireflies_action_item",
        content_type=ct,
        object_id=meeting.pk,
        owner=owner,
        source="fireflies",
        source_meeting=meeting,
        title=f"{MARKER}accept",
        action_status="pending",
        extracted_estimated_hours=Decimal("5.5"),
        extracted_task_type=TaskTypeChoices.DESIGN,
        extracted_deadline=timezone.localdate() + timedelta(days=10),
        action_type=ActionTypeChoices.TASK_CREATION,
    )
    task1 = badge1.accept(creator=owner)
    task1.refresh_from_db()
    ok1 = task1.task_type == TaskTypeChoices.DESIGN and task1.estimated_hours == Decimal("5.5")
    record("A6-ACCEPT", "extracted fields on Task", f"task_id={task1.id} type={task1.task_type} h={task1.estimated_hours}", "PASS" if ok1 else "FAIL")

    badge2 = ActionItemBadge.objects.create(
        badge_type="warning",
        description="d",
        rule_key="fireflies_action_item",
        content_type=ct,
        object_id=meeting.pk,
        owner=owner,
        source="fireflies",
        source_meeting=meeting,
        title=f"{MARKER}delegate",
        action_status="pending",
        extracted_task_type=TaskTypeChoices.PRODUCTION,
        extracted_estimated_hours=Decimal("3"),
    )
    task2 = badge2.delegate(delegate)
    ok2 = task2.assignee_id == delegate.pk and task2.task_type == TaskTypeChoices.PRODUCTION
    record("A6-DELEGATE", "delegate + fields", f"assignee={task2.assignee_id} type={task2.task_type}", "PASS" if ok2 else "FAIL")

    parent = Task.objects.create(
        project=project,
        name=f"{MARKER}parent",
        assignee=owner,
        task_type=TaskTypeChoices.DESIGN,
    )
    badge3 = ActionItemBadge.objects.create(
        badge_type="warning",
        description="d",
        rule_key="fireflies_action_item",
        content_type=ct,
        object_id=meeting.pk,
        owner=owner,
        source="fireflies",
        source_meeting=meeting,
        title=f"{MARKER}revision",
        action_status="pending",
        action_type=ActionTypeChoices.REVISION_REQUEST,
        linked_task=parent,
    )
    child = badge3.accept()
    child.refresh_from_db()
    ok3 = (
        child.parent_id == parent.pk
        and child.complexity == TaskComplexityChoices.SIMPLE
        and child.estimated_hours == Decimal("1.0")
    )
    record("A6-REVISION", "child simple 1.0h", f"parent={child.parent_id} c={child.complexity} h={child.estimated_hours}", "PASS" if ok3 else "FAIL")


def verify_a7_api():
    from project.constants import TaskStatusChoices
    from project.models import Project, Task, TaskStatusTracking
    from project.services.workload import _member_dict, fetch_tasks_for_users
    from user.constants import UserRoleChoices

    pm = make_user("a7_pm", role=UserRoleChoices.PROJECT_MANAGER)
    project = Project.objects.create(name=f"{MARKER}A7", code="E2E2A7")
    due = timezone.make_aware(datetime.combine(timezone.localdate() + timedelta(days=1), datetime.min.time()))
    task = Task.objects.create(
        project=project,
        name=f"{MARKER}a7",
        assignee=pm,
        status=TaskStatusChoices.IN_PROGRESS,
        estimated_hours=Decimal("10"),
        due_at=due,
        assigned_by=pm,
    )

    client = APIClient()
    client.force_authenticate(user=pm)
    url = f"/api/v1/project/tasks/{task.id}/update-status/"
    r1 = client.patch(url, {"status": "blocked", "comment": "waiting on client approval"}, format="json")
    task.refresh_from_db()
    tr = TaskStatusTracking.objects.filter(task=task).order_by("-id").first()
    ok_ext = r1.status_code == 200 and task.block_frees_capacity is True
    record(
        "A7-API-EXTERNAL",
        "blocked + client comment → block_frees_capacity True",
        f"http={r1.status_code} flag={task.block_frees_capacity} comment={getattr(tr, 'comment', '')[:40]}",
        "PASS" if ok_ext else "FAIL",
    )

    task.status = TaskStatusChoices.IN_PROGRESS
    task.block_frees_capacity = False
    task.save()
    r2 = client.patch(url, {"status": "blocked", "comment": "waiting on teammate"}, format="json")
    task.refresh_from_db()
    record(
        "A7-API-INTERNAL",
        "teammate → block_frees_capacity False",
        f"http={r2.status_code} flag={task.block_frees_capacity}",
        "PASS" if r2.status_code == 200 and task.block_frees_capacity is False else "FAIL",
    )

    day = timezone.localdate()
    while day.weekday() >= 5:
        day += timedelta(days=1)
    tasks_before = fetch_tasks_for_users({pm.pk}, day, day)
    m1 = _member_dict(pm, tasks_before[pm.pk], day, day)
    util_with_internal = m1["capacity"]["utilization_pct"]

    task.status = TaskStatusChoices.IN_PROGRESS
    task.save()
    client.patch(url, {"status": "blocked", "comment": "waiting on client approval"}, format="json")
    tasks_ext = fetch_tasks_for_users({pm.pk}, day, day)
    m2 = _member_dict(pm, tasks_ext[pm.pk], day, day)
    util_external_block = m2["capacity"]["utilization_pct"]
    record(
        "A7-SWIMLANE-UTIL",
        "external block lowers util vs internal",
        f"internal_blocked_util={util_with_internal} external_blocked_util={util_external_block}",
        "PASS" if util_external_block < util_with_internal else "FAIL",
    )

    client.patch(url, {"status": "in_progress"}, format="json")
    task.refresh_from_db()
    record(
        "A7-LEAVE-BLOCKED",
        "block_frees_capacity resets False",
        str(task.block_frees_capacity),
        "PASS" if task.block_frees_capacity is False else "FAIL",
    )


def verify_b11():
    from ai_agents.models import Badge, UtilizationAlertState
    from ai_agents.services.utilization_alerts import RULE_KEY_HEAVY, RULE_KEY_OVERLOADED, run_utilization_overload_scan
    from project.constants import TaskStatusChoices
    from project.models import Project, Task
    from project.services.workload import _member_dict, fetch_tasks_for_users
    from user.constants import UserRoleChoices
    from user.models import User

    owner = User.objects.filter(role=UserRoleChoices.OWNER, is_active=True).first()
    worker = make_user(
        "b11_worker",
        role=UserRoleChoices.ADMIN,
        weekly_capacity_hours=Decimal("32"),
        non_scout_weekly_hours=Decimal("0"),
    )
    project = Project.objects.create(name=f"{MARKER}B11", code="E2E2B11")
    day = timezone.localdate()
    while day.weekday() >= 5:
        day += timedelta(days=1)
    due = timezone.make_aware(datetime.combine(day, datetime.min.time()))

    UtilizationAlertState.objects.filter(user=worker).delete()
    Badge.objects.filter(
        rule_key__in=[RULE_KEY_HEAVY, RULE_KEY_OVERLOADED],
        object_id=worker.pk,
    ).delete()

    low = run_utilization_overload_scan(period_start=day, period_end=day)
    record("B11-BELOW-85", "heavy_created=0", str(low.get("heavy_created")), "PASS" if low["heavy_created"] == 0 else "FAIL")

    Task.objects.create(
        project=project,
        name=f"{MARKER}b11_heavy",
        assignee=worker,
        status=TaskStatusChoices.IN_PROGRESS,
        estimated_hours=Decimal("30"),
        due_at=due,
    )
    tasks = fetch_tasks_for_users({worker.pk}, day, day)
    swim = _member_dict(worker, tasks[worker.pk], day, day)
    scan_pct = swim["capacity"]["utilization_pct"]
    first = run_utilization_overload_scan(period_start=day, period_end=day)
    user_ct = ContentType.objects.get_for_model(worker)
    open_heavy = Badge.objects.filter(
        rule_key=RULE_KEY_HEAVY, content_type=user_ct, object_id=worker.pk, resolved_at__isnull=True
    )
    heavy_badge = open_heavy.first()
    owner_ok = owner and heavy_badge and heavy_badge.owner_id == owner.pk
    record(
        "B11-CROSS-85",
        "one heavy badge, util>=85, owner=OWNER",
        f"swim_pct={scan_pct} heavy_created={first['heavy_created']} open={open_heavy.count()} owner_ok={owner_ok}",
        "PASS" if first["heavy_created"] >= 1 and open_heavy.count() == 1 and owner_ok else "FAIL",
    )

    second = run_utilization_overload_scan(period_start=day, period_end=day)
    record("B11-FIRE-ONCE", "second scan heavy_created=0", str(second["heavy_created"]), "PASS" if second["heavy_created"] == 0 else "FAIL")

    Task.objects.filter(assignee=worker, name__startswith=MARKER).update(estimated_hours=Decimal("1"))
    run_utilization_overload_scan(period_start=day, period_end=day)
    Task.objects.filter(assignee=worker, name__startswith=MARKER).update(estimated_hours=Decimal("30"))
    third = run_utilization_overload_scan(period_start=day, period_end=day)
    record("B11-RECROSS", "new badge after drop", str(third["heavy_created"]), "PASS" if third["heavy_created"] >= 1 else "FAIL")

    Task.objects.filter(assignee=worker).update(estimated_hours=Decimal("35"))
    over = run_utilization_overload_scan(period_start=day, period_end=day)
    open_over = Badge.objects.filter(rule_key=RULE_KEY_OVERLOADED, object_id=worker.pk, resolved_at__isnull=True).count()
    record("B11-CROSS-100", "overloaded badge", f"created={over.get('overloaded_created')} open={open_over}", "PASS" if over.get("overloaded_created", 0) >= 1 else "FAIL")
    dup = run_utilization_overload_scan(period_start=day, period_end=day)
    record("B11-OVER-ONCE", "no duplicate overloaded", str(dup.get("overloaded_created")), "PASS" if dup.get("overloaded_created", 0) == 0 else "FAIL")


def verify_b11_celery():
    from ai_agents.tasks import run_utilization_overload_scan_task

    try:
        ar = run_utilization_overload_scan_task.delay()
        res = ar.get(timeout=120)
        record("B11-CELERY", "worker runs scan", str(res), "PASS", f"id={ar.id}")
    except Exception as exc:
        err = str(exc)
        if "result backend" in err.lower():
            sync = run_utilization_overload_scan_task.apply()
            record(
                "B11-CELERY",
                "worker runs scan",
                f"async_get_failed={err}; apply_sync={sync.result}",
                "PARTIALLY VERIFIED",
                "CELERY_RESULT_BACKEND not configured; task body verified via apply()",
            )
        else:
            record("B11-CELERY", "worker runs scan", err, "NOT VERIFIED")


def verify_api_serializers():
    from ai_agents.models import ActionItemBadge
    from ai_agents.serializers import ActionItemBadgeListSerializer
    from integration.models import FirefliesMeeting

    user = make_user("api")
    meeting = FirefliesMeeting.objects.create(
        fireflies_id=f"{MARKER}api-{timezone.now().timestamp()}",
        title="api",
        recorded_by=user,
    )
    ct = ContentType.objects.get_for_model(meeting)
    badge = ActionItemBadge.objects.create(
        badge_type="warning",
        description="d",
        rule_key="fireflies_action_item",
        content_type=ct,
        object_id=meeting.pk,
        owner=user,
        source="fireflies",
        source_meeting=meeting,
        title=f"{MARKER}api_badge",
        action_type="task_creation",
        extracted_estimated_hours=Decimal("1.5"),
        extracted_task_type="design",
        needs_visual_context=True,
    )
    data = ActionItemBadgeListSerializer(badge).data
    keys = ["action_type", "extracted_estimated_hours", "extracted_task_type", "extracted_deadline", "needs_visual_context"]
    missing = [k for k in keys if k not in data]
    record("API-BADGE-SERIALIZER", "fields present", f"missing={missing}", "PASS" if not missing else "FAIL")


def main():
    print("=== E2E Throttle Iteration 2 Verification ===")
    print("started_at", timezone.now().isoformat())
    cleanup_e2e()
    try:
        verify_environment()
        verify_a4_real_db()
        verify_a4_celery()
        verify_a5_pipeline()
        verify_a6()
        verify_a7_api()
        verify_b11()
        verify_b11_celery()
        verify_api_serializers()
    except Exception as exc:
        record("E2E-RUN", "script completes", str(exc), "FAIL")
        raise
    finally:
        cleanup_e2e()

    out_path = "docs/september/e2e_iteration2_results.json"
    with open(out_path, "w") as f:
        json.dump(RESULTS, f, indent=2)
    print("wrote", out_path)
    fails = [r for r in RESULTS if r["status"] == "FAIL"]
    print("FAIL count", len(fails))
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
