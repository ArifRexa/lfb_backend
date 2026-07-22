"""Week 2 Thursday — Badge-1 and Badge-3 verification tests."""

from datetime import date, datetime, timedelta

from django.conf import settings
from django.contrib.contenttypes.models import ContentType
from django.test import TestCase, override_settings
from django.utils import timezone

from ai_agents.models import Badge, BadgeType
from ai_agents.services.badge_actions import apply_option
from ai_agents.services.badge_rules import get_options_for_rule
from ai_agents.services.burnout_detection import (
    RULE_KEY_BURNOUT,
    RULE_KEY_NO_ACTIVITY,
    auto_resolve_recovered_burnout_badges,
    burnout_streak_length,
    completed_warehouse_count,
    create_burnout_badge,
    inactivity_streak_length,
    is_burnout_suppressed,
    run_daily_warehouse_burnout_scan,
)
from ai_agents.services.time_email_mismatch import (
    RULE_KEY,
    current_week_bounds,
    mismatch_still_applies,
    run_weekly_time_email_mismatch_scan,
    user_has_client_comms,
)
from integration.models.gmail import GmailAccount, GmailEmail
from project.constants import TaskStatusChoices
from project.models.project import Project
from project.models.task import Task, TimeTracker
from user.constants import UserRoleChoices
from user.models import User


def _uid():
    import uuid

    return uuid.uuid4().hex[:8]


def _make_user(name, role=UserRoleChoices.OTHER, **kwargs):
    uid = _uid()
    return User.objects.create_user(
        email=f"{name.lower()}{uid}@example.com",
        username=f"{name.lower()}{uid}",
        name=name,
        password="testpass",
        role=role,
        **kwargs,
    )


def _make_client_user(name="Client Co"):
    uid = _uid()
    return User.objects.create_user(
        email=f"client{uid}@example.com",
        username=f"client{uid}",
        name=name,
        password="testpass",
        role=UserRoleChoices.CLIENT,
    )


def _make_project(owner=None, client=None):
    if owner is None:
        owner = _make_user("Owner", role=UserRoleChoices.OWNER)
    return Project.objects.create(
        name=f"Project {_uid()}",
        status="pending",
        created_by=owner,
        client=client,
        start_date=date.today() - timedelta(days=30),
        est_end_date=date.today() + timedelta(days=30),
    )


def _make_task(project, assignee=None, **kwargs):
    return Task.objects.create(
        project=project,
        assignee=assignee,
        name=kwargs.pop("name", "Thursday Task"),
        status=kwargs.pop("status", TaskStatusChoices.PENDING),
        **kwargs,
    )


@override_settings(
    TIME_EMAIL_MISMATCH_THRESHOLD_HOURS=4.0,
    TIME_EMAIL_MISMATCH_NEW_HIRE_DAYS=14,
    BURNOUT_THRESHOLD_PCT=35.0,
    BURNOUT_STREAK_DAYS=3,
    WAREHOUSE_INACTIVITY_STREAK_DAYS=3,
    BURNOUT_AUTO_RESOLVE_BELOW_AVG_DAYS=2,
)
class Badge1TimeEmailMismatchTests(TestCase):
    def setUp(self):
        self.supervisor = _make_user("Jana", role=UserRoleChoices.PRODUCTION_LEAD)
        self.worker = _make_user("Worker", role=UserRoleChoices.JR_PRODUCTION)
        self.client_user = _make_client_user()
        self.project = _make_project(owner=self.supervisor, client=self.client_user)
        self.task = _make_task(self.project, assignee=self.worker)
        self.monday, self.sunday = current_week_bounds()
        tenure = timezone.now() - timedelta(days=30)
        User.objects.filter(pk__in=[self.supervisor.pk, self.worker.pk]).update(
            created_at=tenure
        )

    def test_celery_schedule_friday_3pm(self):
        schedule = settings.CELERY_BEAT_SCHEDULE
        self.assertIn("run-friday-time-email-mismatch-scan", schedule)
        entry = schedule["run-friday-time-email-mismatch-scan"]
        self.assertEqual(entry["task"], "ai_agents.run_time_email_mismatch_scan")
        cron = entry["schedule"]
        self.assertEqual(cron.hour, {15})
        self.assertEqual(cron.day_of_week, {5})

    def _log_hours(self, hours=5):
        TimeTracker.objects.create(
            user=self.worker,
            task=self.task,
            date=self.monday,
            total_duration=timedelta(hours=hours),
        )

    def test_scan_creates_badge_when_hours_without_comms(self):
        self._log_hours(5)
        result = run_weekly_time_email_mismatch_scan()
        self.assertGreaterEqual(result["created"], 1)
        badge = Badge.objects.get(
            rule_key=RULE_KEY,
            resolved_at__isnull=True,
            resolution_data__team_member_id=self.worker.pk,
            resolution_data__client_id=self.client_user.pk,
        )
        self.assertEqual(badge.badge_type, BadgeType.WARNING)
        self.assertEqual(badge.resolution_data["hours_logged"], 5.0)

    def test_email_comms_prevents_mismatch(self):
        self._log_hours(5)
        account = GmailAccount.objects.create(
            user=self.worker,
            email_address=self.worker.email,
            access_token="t",
            refresh_token="t",
            token_expiry=timezone.now() + timedelta(hours=1),
        )
        GmailEmail.objects.create(
            gmail_account=account,
            sender_email=self.worker.email,
            message_id=f"msg-{_uid()}",
            thread_id=f"thread-{_uid()}",
            received_at=timezone.make_aware(
                datetime.combine(self.monday, datetime.min.time())
            ),
            project=self.project,
            client=self.client_user,
        )
        self.assertTrue(
            user_has_client_comms(self.worker, self.client_user.pk, self.monday, self.sunday)
        )
        result = run_weekly_time_email_mismatch_scan()
        self.assertEqual(result["created"], 0)
        self.assertFalse(
            Badge.objects.filter(
                rule_key=RULE_KEY,
                resolution_data__team_member_id=self.worker.pk,
                resolved_at__isnull=True,
            ).exists()
        )

    def test_new_hire_excluded(self):
        new_user = _make_user("Newbie", role=UserRoleChoices.JR_PRODUCTION)
        User.objects.filter(pk=new_user.pk).update(
            created_at=timezone.now() - timedelta(days=3)
        )
        new_user.refresh_from_db()
        task = _make_task(self.project, assignee=new_user)
        TimeTracker.objects.create(
            user=new_user,
            task=task,
            date=self.monday,
            total_duration=timedelta(hours=6),
        )
        result = run_weekly_time_email_mismatch_scan()
        self.assertFalse(
            Badge.objects.filter(
                rule_key=RULE_KEY,
                resolution_data__team_member_id=new_user.pk,
                resolved_at__isnull=True,
            ).exists()
        )
        self.assertGreaterEqual(result["skipped"], 1)

    def test_resolve_clears_mismatch(self):
        self._log_hours(5)
        run_weekly_time_email_mismatch_scan()
        badge = Badge.objects.get(
            rule_key=RULE_KEY,
            resolved_at__isnull=True,
            resolution_data__team_member_id=self.worker.pk,
        )
        ok, result, err = apply_option(badge, "time_correct_internal", {})
        self.assertTrue(ok, err)
        badge.refresh_from_db()
        self.assertIsNotNone(badge.resolved_at)
        self.assertEqual(result["action"], "time_correct_internal")

    def test_rescan_does_not_recreate_after_comms(self):
        self._log_hours(5)
        run_weekly_time_email_mismatch_scan()
        badge = Badge.objects.get(rule_key=RULE_KEY, resolved_at__isnull=True)
        account = GmailAccount.objects.create(
            user=self.worker,
            email_address=self.worker.email,
            access_token="t",
            refresh_token="t",
            token_expiry=timezone.now() + timedelta(hours=1),
        )
        GmailEmail.objects.create(
            gmail_account=account,
            sender_email=self.worker.email,
            message_id=f"msg-{_uid()}",
            thread_id=f"thread-{_uid()}",
            received_at=timezone.make_aware(
                datetime.combine(self.monday, datetime.min.time())
            ),
            project=self.project,
            client=self.client_user,
        )
        refresh = run_weekly_time_email_mismatch_scan()
        badge.refresh_from_db()
        self.assertIsNotNone(badge.resolved_at)
        self.assertGreaterEqual(refresh["resolved"], 1)
        self.assertFalse(
            Badge.objects.filter(rule_key=RULE_KEY, resolved_at__isnull=True).exists()
        )

    def test_mismatch_options_match_spec(self):
        options = get_options_for_rule(RULE_KEY)
        labels = {o["label"] for o in options}
        self.assertIn("Time is correct — internal work", labels)
        self.assertIn("Wrong project", labels)
        self.assertIn("Offline", labels)
        self.assertIn("Needs investigation", labels)

    def test_needs_investigation_keeps_badge_open(self):
        self._log_hours(5)
        run_weekly_time_email_mismatch_scan()
        badge = Badge.objects.get(rule_key=RULE_KEY, resolved_at__isnull=True)
        ok, result, err = apply_option(badge, "needs_investigation", {})
        self.assertTrue(ok, err)
        badge.refresh_from_db()
        self.assertIsNone(badge.resolved_at)
        self.assertTrue(badge.escalated)


@override_settings(
    BURNOUT_THRESHOLD_PCT=35.0,
    BURNOUT_STREAK_DAYS=3,
    WAREHOUSE_INACTIVITY_STREAK_DAYS=3,
    BURNOUT_AUTO_RESOLVE_BELOW_AVG_DAYS=2,
)
class Badge3BurnoutDetectionTests(TestCase):
    def setUp(self):
        self.jana = _make_user("Jana", role=UserRoleChoices.PRODUCTION_LEAD)
        self.andy = _make_user("Andy", role=UserRoleChoices.OWNER)
        self.katie = _make_user("Katie", role=UserRoleChoices.WAREHOUSE)
        self.project = _make_project(owner=self.andy)

    def test_celery_schedule_daily_6pm(self):
        schedule = settings.CELERY_BEAT_SCHEDULE
        self.assertIn("run-daily-warehouse-burnout-scan", schedule)
        entry = schedule["run-daily-warehouse-burnout-scan"]
        self.assertEqual(entry["task"], "ai_agents.run_warehouse_burnout_scan")
        self.assertEqual(entry["schedule"].hour, {18})

    def _complete_tasks(self, user, day: date, count: int):
        for index in range(count):
            task = _make_task(
                self.project,
                assignee=user,
                name=f"Warehouse {day} {index}",
                status=TaskStatusChoices.COMPLETED,
            )
            aware = timezone.make_aware(datetime.combine(day, datetime.min.time()))
            Task.objects.filter(pk=task.pk).update(completed_at=aware)

    def _seed_average(self, user, *, through: date, daily: int = 2):
        cursor = through - timedelta(days=35)
        while cursor <= through:
            if cursor.weekday() < 5:
                self._complete_tasks(user, cursor, daily)
            cursor += timedelta(days=1)

    def test_burnout_badge_after_three_day_streak(self):
        through = date(2026, 7, 17)  # Friday
        self._seed_average(self.katie, through=through - timedelta(days=4), daily=2)
        wed = through - timedelta(days=2)
        thu = through - timedelta(days=1)
        for day in (wed, thu, through):
            self._complete_tasks(self.katie, day, 5)

        self.assertGreaterEqual(burnout_streak_length(self.katie, through=through), 3)
        badge = create_burnout_badge(self.katie, through=through, streak_days=3)
        self.assertIsNotNone(badge)
        self.assertEqual(badge.rule_key, RULE_KEY_BURNOUT)
        routed_ids = set(badge.routed_to.values_list("id", flat=True))
        self.assertIn(self.andy.pk, routed_ids)
        self.assertIn(self.jana.pk, routed_ids)

    def test_burnout_fires_once_per_streak(self):
        through = date(2026, 7, 17)
        self._seed_average(self.katie, through=through - timedelta(days=4), daily=2)
        for day in (through - timedelta(days=2), through - timedelta(days=1), through):
            self._complete_tasks(self.katie, day, 5)

        first = run_daily_warehouse_burnout_scan(through=through)
        self.assertGreaterEqual(first["burnout_created"], 1)
        second = run_daily_warehouse_burnout_scan(through=through)
        self.assertEqual(second["burnout_created"], 0)
        open_count = Badge.objects.filter(
            rule_key=RULE_KEY_BURNOUT,
            object_id=self.katie.pk,
            resolved_at__isnull=True,
        ).count()
        self.assertEqual(open_count, 1)

    def test_inactivity_badge_after_zero_streak(self):
        through = date(2026, 7, 17)
        for offset in (1, 2, 3):
            day = through - timedelta(days=offset)
            if day.weekday() < 5:
                continue
        wed, thu, fri = date(2026, 7, 15), date(2026, 7, 16), date(2026, 7, 17)
        self.assertGreaterEqual(inactivity_streak_length(self.katie, through=fri), 3)
        result = run_daily_warehouse_burnout_scan(through=fri)
        self.assertGreaterEqual(result["inactivity_created"], 1)
        badge = Badge.objects.get(
            rule_key=RULE_KEY_NO_ACTIVITY,
            object_id=self.katie.pk,
            resolved_at__isnull=True,
        )
        self.assertEqual(badge.owner_id, self.jana.pk)

    def test_auto_resolve_when_below_average(self):
        through = date(2026, 7, 17)  # Friday burnout peak
        self._seed_average(self.katie, through=through - timedelta(days=10), daily=4)
        for day in (through - timedelta(days=2), through - timedelta(days=1), through):
            self._complete_tasks(self.katie, day, 8)
        create_burnout_badge(self.katie, through=through, streak_days=3)

        # Two consecutive working days below rolling average
        thu = date(2026, 7, 23)
        fri = date(2026, 7, 24)
        self._complete_tasks(self.katie, thu, 1)
        self._complete_tasks(self.katie, fri, 1)

        result = auto_resolve_recovered_burnout_badges(through=fri)
        self.assertGreaterEqual(result["resolved"], 1)
        self.assertFalse(
            Badge.objects.filter(
                rule_key=RULE_KEY_BURNOUT,
                object_id=self.katie.pk,
                resolved_at__isnull=True,
            ).exists()
        )

    def test_burnout_resolution_lifecycle(self):
        through = date(2026, 7, 17)
        badge = create_burnout_badge(self.katie, through=through, streak_days=3)
        options = get_options_for_rule(RULE_KEY_BURNOUT)
        keys = {o["key"] for o in options}
        self.assertIn("burnout_redistributed", keys)
        self.assertIn("burnout_suppress_until", keys)

        ok, result, err = apply_option(badge, "burnout_redistributed", {})
        self.assertTrue(ok, err)
        badge.refresh_from_db()
        self.assertIsNotNone(badge.resolved_at)
        self.assertEqual(result["action"], "burnout_redistributed")

    def test_suppress_until_blocks_recreate(self):
        through = date(2026, 7, 17)
        badge = create_burnout_badge(self.katie, through=through, streak_days=3)
        future = through + timedelta(days=14)
        ok, _, err = apply_option(
            badge,
            "burnout_suppress_until",
            {"until": str(future)},
        )
        self.assertTrue(ok, err)
        self.assertTrue(is_burnout_suppressed(self.katie, RULE_KEY_BURNOUT, today=through))
        second = create_burnout_badge(self.katie, through=through, streak_days=3)
        self.assertIsNone(second)

    def test_monitoring_snooze_keeps_badge_open(self):
        through = date(2026, 7, 17)
        badge = create_burnout_badge(self.katie, through=through, streak_days=3)
        ok, result, err = apply_option(badge, "burnout_monitoring", {})
        self.assertTrue(ok, err)
        badge.refresh_from_db()
        self.assertIsNone(badge.resolved_at)
        self.assertIsNotNone(badge.snoozed_until)
