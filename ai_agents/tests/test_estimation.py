"""
Throttle Iteration 1 — A1 Phase 1 estimation engine unit tests.

Run:
    python manage.py test ai_agents.tests.test_estimation --keepdb -v2
"""

from decimal import Decimal
from unittest.mock import MagicMock, patch

from django.test import TestCase

from ai_agents.services.estimation import (
    ABSOLUTE_FALLBACK_HOURS,
    STATIC_DEFAULTS,
    apply_estimation_fields,
    estimate_task_hours,
    infer_complexity,
)


class InferComplexityTests(TestCase):
    def test_complex_signals(self):
        self.assertEqual(infer_complexity("Full brand identity suite"), "complex")
        self.assertEqual(infer_complexity("Campaign kickoff", "rebrand work"), "complex")

    def test_simple_signals(self):
        self.assertEqual(infer_complexity("Quick logo tweak"), "simple")
        self.assertEqual(infer_complexity("Minor fix", "small update"), "simple")

    def test_default_medium(self):
        self.assertEqual(infer_complexity("Prepare mockups"), "medium")
        self.assertEqual(infer_complexity("", ""), "medium")

    def test_complex_wins_over_simple(self):
        # Both "brand" (complex) and "edit" (simple) appear — complex first.
        self.assertEqual(infer_complexity("Brand identity edit"), "complex")


class StaticDefaultsTests(TestCase):
    def test_all_required_pairs_present(self):
        types = {
            "production",
            "design",
            "photography",
            "video_edit",
            "warehouse",
            "social_post",
            "system",
        }
        complexities = {"simple", "medium", "complex"}
        for task_type in types:
            for complexity in complexities:
                self.assertIn(
                    (task_type, complexity),
                    STATIC_DEFAULTS,
                    msg=f"missing STATIC_DEFAULTS[{task_type!r}, {complexity!r}]",
                )

    def test_spec_values(self):
        self.assertEqual(STATIC_DEFAULTS[("design", "medium")], 8.0)
        self.assertEqual(STATIC_DEFAULTS[("warehouse", "simple")], 0.5)
        self.assertEqual(STATIC_DEFAULTS[("production", "complex")], 12.0)
        self.assertEqual(STATIC_DEFAULTS[("video_edit", "complex")], 15.0)


class EstimateTaskHoursTests(TestCase):
    def test_static_lookup(self):
        hours = estimate_task_hours("design", "medium", "Logo", "")
        self.assertEqual(hours, 8.0)
        self.assertIsInstance(hours, float)

    def test_absolute_fallback_unknown_type(self):
        hours = estimate_task_hours(None, "medium", "Mystery", "")
        self.assertEqual(hours, ABSOLUTE_FALLBACK_HOURS)

    def test_absolute_fallback_unknown_pair(self):
        hours = estimate_task_hours("not_a_type", "medium", "X", "")
        self.assertEqual(hours, ABSOLUTE_FALLBACK_HOURS)

    def test_baseline_preferred_when_present(self):
        fake_row = MagicMock()
        fake_row.average_hours = Decimal("6.25")
        with patch(
            "ai_agents.services.estimation._baseline_hours",
            return_value=6.25,
        ):
            hours = estimate_task_hours("design", "medium", "Logo", "")
        self.assertEqual(hours, 6.25)

    def test_baseline_database_error_falls_through(self):
        from django.db import DatabaseError

        # Soft path: missing/broken baseline table must not raise; use static.
        with patch("ai_agents.models.EstimationBaseline.objects") as mock_objects:
            mock_objects.filter.side_effect = DatabaseError("no table")
            hours = estimate_task_hours("design", "medium", "Logo", "")
        self.assertEqual(hours, 8.0)


class ApplyEstimationFieldsTests(TestCase):
    def test_fills_null_fields(self):
        task = MagicMock()
        task.task_type = None
        task.complexity = None
        task.estimated_hours = None
        task.name = "Design logo mockup"
        task.description_text = ""
        task.description = ""
        task.assignee = None
        task.project = None

        mutated = apply_estimation_fields(task)

        self.assertIn("task_type", mutated)
        self.assertIn("complexity", mutated)
        self.assertIn("estimated_hours", mutated)
        self.assertEqual(task.task_type, "design")
        self.assertEqual(task.complexity, "medium")
        self.assertEqual(float(task.estimated_hours), 8.0)

    def test_preserves_explicit_values(self):
        task = MagicMock()
        task.task_type = "warehouse"
        task.complexity = "simple"
        task.estimated_hours = Decimal("0.5")
        task.name = "Design brand campaign"
        task.description_text = ""
        task.description = ""
        task.assignee = None
        task.project = None

        mutated = apply_estimation_fields(task)

        self.assertEqual(mutated, [])
        self.assertEqual(task.task_type, "warehouse")
        self.assertEqual(task.complexity, "simple")
        self.assertEqual(task.estimated_hours, Decimal("0.5"))
