"""A8 — EstimationSignal computation and application."""

from datetime import timedelta
from decimal import Decimal

from django.test import TestCase
from django.utils import timezone

from ai_agents.models import EstimationBaseline, EstimationSignal
from ai_agents.services.estimation import estimate_task_hours
from ai_agents.services.estimation_signals import compute_estimation_signals
from project.constants import TaskComplexityChoices, TaskStatusChoices, TaskTypeChoices
from project.models import Project, Task, TimeTracker
from user.constants import UserRoleChoices
from user.models import User


class EstimationSignalTests(TestCase):
    def setUp(self):
        self.client_user = User.objects.create_user(
            email="sig_client@wearelfb.com",
            username="sig_client@wearelfb.com",
            password="Password123!",
            name="Sig Client",
            role=UserRoleChoices.CLIENT,
        )
        self.worker = User.objects.create_user(
            email="sig_worker@wearelfb.com",
            username="sig_worker@wearelfb.com",
            password="Password123!",
            name="Sig Worker",
        )
        self.project = Project.objects.create(
            name="Sig Project", code="SIGP", client=self.client_user
        )
        EstimationBaseline.objects.create(
            task_type=TaskTypeChoices.DESIGN,
            complexity=TaskComplexityChoices.MEDIUM,
            average_hours=Decimal("4.00"),
            median_hours=Decimal("4.00"),
            p75_hours=Decimal("4.00"),
            sample_count=5,
            last_calibrated_at=timezone.now(),
        )
        day = timezone.localdate()
        for i, hrs in enumerate([4, 4, 4, 4, 4]):
            t = Task.objects.create(
                project=self.project,
                name=f"Sig task {i}",
                assignee=self.worker,
                status=TaskStatusChoices.COMPLETED,
                task_type=TaskTypeChoices.DESIGN,
                complexity=TaskComplexityChoices.MEDIUM,
            )
            TimeTracker.objects.create(
                user=self.worker,
                task=t,
                date=day,
                total_duration=timedelta(hours=hrs),
            )

    def test_person_velocity_signal_and_apply(self):
        stats = compute_estimation_signals()
        self.assertGreaterEqual(stats["person_groups"], 1)
        row = EstimationSignal.objects.filter(
            signal_type="person_velocity",
            user_id=self.worker.id,
            sample_count__gte=5,
        ).first()
        self.assertIsNotNone(row)
        self.assertEqual(float(row.multiplier), 1.0)

        hours = estimate_task_hours(
            TaskTypeChoices.DESIGN,
            TaskComplexityChoices.MEDIUM,
            "Test",
            "",
            assignee=self.worker,
            client=self.client_user,
        )
        self.assertEqual(hours, 4.0)

    def test_person_and_client_multipliers_combine_at_n5(self):
        """base × person × client when both signals qualify."""
        isolated_client = User.objects.create_user(
            email="sig_client2@wearelfb.com",
            username="sig_client2@wearelfb.com",
            password="Password123!",
            name="Sig Client 2",
            role=UserRoleChoices.CLIENT,
        )
        isolated_project = Project.objects.create(
            name="Sig Project 2", code="SIG2", client=isolated_client
        )
        slow_worker = User.objects.create_user(
            email="slow_worker@wearelfb.com",
            username="slow_worker@wearelfb.com",
            password="Password123!",
            name="Slow",
        )
        day = timezone.localdate()
        for i in range(5):
            t = Task.objects.create(
                project=isolated_project,
                name=f"Slow task {i}",
                assignee=slow_worker,
                status=TaskStatusChoices.COMPLETED,
                task_type=TaskTypeChoices.DESIGN,
                complexity=TaskComplexityChoices.MEDIUM,
            )
            TimeTracker.objects.create(
                user=slow_worker,
                task=t,
                date=day,
                total_duration=timedelta(hours=6),
            )
        compute_estimation_signals()
        person = EstimationSignal.objects.get(
            signal_type="person_velocity",
            user_id=slow_worker.id,
        )
        client = EstimationSignal.objects.get(
            signal_type="client_multiplier",
            client_id=isolated_client.id,
        )
        self.assertEqual(person.sample_count, 5)
        self.assertEqual(float(person.multiplier), 1.5)
        self.assertEqual(float(client.multiplier), 1.5)

        hours = estimate_task_hours(
            TaskTypeChoices.DESIGN,
            TaskComplexityChoices.MEDIUM,
            "x",
            "",
            assignee=slow_worker,
            client=isolated_client,
        )
        self.assertAlmostEqual(hours, 9.0, places=2)

    def test_signals_not_applied_below_n5(self):
        EstimationSignal.objects.all().delete()
        EstimationSignal.objects.create(
            signal_type="person_velocity",
            task_type=TaskTypeChoices.DESIGN,
            complexity=TaskComplexityChoices.MEDIUM,
            user_id=self.worker.id,
            sample_count=4,
            multiplier=Decimal("2.000"),
            last_computed_at=timezone.now(),
        )
        hours = estimate_task_hours(
            TaskTypeChoices.DESIGN,
            TaskComplexityChoices.MEDIUM,
            "x",
            "",
            assignee=self.worker,
            client=self.client_user,
        )
        self.assertEqual(hours, 4.0)

    def test_no_multiplier_clamp_on_extreme_ratio(self):
        EstimationSignal.objects.all().delete()
        EstimationSignal.objects.create(
            signal_type="person_velocity",
            task_type=TaskTypeChoices.DESIGN,
            complexity=TaskComplexityChoices.MEDIUM,
            user_id=self.worker.id,
            sample_count=10,
            multiplier=Decimal("3.500"),
            last_computed_at=timezone.now(),
        )
        hours = estimate_task_hours(
            TaskTypeChoices.DESIGN,
            TaskComplexityChoices.MEDIUM,
            "x",
            "",
            assignee=self.worker,
        )
        self.assertAlmostEqual(hours, 14.0, places=2)

        parent = Task.objects.create(
            project=self.project,
            name="Parent",
            status=TaskStatusChoices.COMPLETED,
            task_type=TaskTypeChoices.DESIGN,
            complexity=TaskComplexityChoices.MEDIUM,
        )
        Task.objects.create(
            project=self.project,
            name="Child revision",
            parent=parent,
            status=TaskStatusChoices.IN_PROGRESS,
            task_type=TaskTypeChoices.DESIGN,
            complexity=TaskComplexityChoices.SIMPLE,
        )
        for i in range(4):
            Task.objects.create(
                project=self.project,
                name=f"Parent batch {i}",
                status=TaskStatusChoices.COMPLETED,
                task_type=TaskTypeChoices.DESIGN,
                complexity=TaskComplexityChoices.MEDIUM,
            )
        compute_estimation_signals()
        rev = EstimationSignal.objects.filter(signal_type="revision_probability").first()
        if rev and rev.sample_count >= 5:
            hours_with = estimate_task_hours(
                TaskTypeChoices.DESIGN,
                TaskComplexityChoices.MEDIUM,
                "x",
                "",
                client=self.client_user,
            )
            EstimationSignal.objects.filter(signal_type="person_velocity").delete()
            EstimationSignal.objects.filter(signal_type="client_multiplier").delete()
            hours_baseline_only = estimate_task_hours(
                TaskTypeChoices.DESIGN,
                TaskComplexityChoices.MEDIUM,
                "x",
                "",
                client=self.client_user,
            )
            self.assertEqual(hours_with, hours_baseline_only)
