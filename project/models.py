from __future__ import annotations
from random import choice

from django.db import models
from django.utils import timezone

from user.constants import UserRoleChoices
from user.models import ModelMixin
from project.constants import (
    ProjectComplexityChoices,
    ProjectStatusChoices,
    ProjectWorkTypeChoices,
)


USER_MODEL = "user.User"


class Project(ModelMixin):
    """Minimal project model."""

    client = models.ForeignKey(
        USER_MODEL,
        on_delete=models.CASCADE,
        limit_choices_to={"role": UserRoleChoices.CLIENT},
    )
    name = models.CharField(max_length=255)
    description = models.TextField(blank=True, default="")
    start_date = models.DateField(blank=True, null=True)
    est_end_date = models.DateField(blank=True, null=True)
    desired_due_date = models.DateField(blank=True, null=True)
    brief = models.TextField(blank=True, default="")
    complexity = models.TextField(
        choices=ProjectComplexityChoices.choices,
        default=ProjectComplexityChoices.SIMPLE,
    )
    priority = models.IntegerField(
        default=3,
        choices=(
            (1, "Urgent"),
            (2, "High"),
            (3, "Medium"),
            (4, "Low"),
        ),
    )
    status = models.TextField(
        choices=ProjectStatusChoices.choices,
        default=ProjectStatusChoices.PENDING,
    )
    pending_at = models.DateTimeField(blank=True, null=True)
    in_progress_at = models.DateTimeField(blank=True, null=True)
    completed_at = models.DateTimeField(blank=True, null=True)
    cancelled_at = models.DateTimeField(blank=True, null=True)
    work_type = models.CharField(
        blank=True, choices=ProjectWorkTypeChoices.choices, max_length=100
    )

    def __str__(self):
        return self.name


class Task(ModelMixin):
    """Work item assigned within a project with built-in timer (no membership or sessions table)."""

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        IN_PROGRESS = "in_progress", "In Progress"
        PAUSED = "paused", "Paused"
        COMPLETED = "completed", "Completed"
        CANCELLED = "cancelled", "Cancelled"

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="tasks")
    name = models.CharField(max_length=255)
    description = models.TextField(blank=True, default="")

    # Hierarchy (optional): allow sub‑tasks
    parent = models.ForeignKey(
        "self", on_delete=models.CASCADE, blank=True, null=True, related_name="subtasks"
    )

    # Assignment
    assignee = models.ForeignKey(
        USER_MODEL,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="assigned_tasks",
    )
    assigned_by = models.ForeignKey(
        USER_MODEL,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="tasks_assigned",
    )

    # Scheduling / lifecycle
    due_at = models.DateTimeField(blank=True, null=True)
    started_at = models.DateTimeField(blank=True, null=True)
    completed_at = models.DateTimeField(blank=True, null=True)
    status = models.CharField(
        max_length=16, choices=Status.choices, default=Status.PENDING
    )
    priority = models.PositiveSmallIntegerField(
        default=3, help_text="1=highest, 5=lowest"
    )

    # Time tracking (no session rows)
    total_tracked_seconds = models.BigIntegerField(default=0)
    timer_started_at = models.DateTimeField(
        blank=True,
        null=True,
        help_text="Set when the timer is running; null when paused/stopped",
    )

    class Meta:
        indexes = [
            models.Index(fields=["project", "status"]),
            models.Index(fields=["assignee"]),
            models.Index(fields=["due_at"]),
        ]

    @property
    def is_active(self) -> bool:
        return self.status in {self.Status.IN_PROGRESS, self.Status.PAUSED}

    @property
    def current_session_seconds(self) -> int:
        if not self.timer_started_at:
            return 0
        return max(0, int((timezone.now() - self.timer_started_at).total_seconds()))

    @property
    def total_including_current_seconds(self) -> int:
        return self.total_tracked_seconds + self.current_session_seconds

    @property
    def total_tracked_hours(self) -> float:
        return self.total_including_current_seconds / 3600.0

    def _commit_running_time(self):
        if self.timer_started_at:
            self.total_tracked_seconds += self.current_session_seconds
            self.timer_started_at = None

    def start(self, by_user=None):
        if not self.started_at:
            self.started_at = timezone.now()
        if not self.timer_started_at:
            self.timer_started_at = timezone.now()
        self.status = self.Status.IN_PROGRESS
        self.save(
            update_fields=[
                "started_at",
                "timer_started_at",
                "status",
                "total_tracked_seconds",
            ]
        )

    def pause(self):
        if self.status != self.Status.IN_PROGRESS:
            return
        self._commit_running_time()
        self.status = self.Status.PAUSED
        self.save(update_fields=["timer_started_at", "status", "total_tracked_seconds"])

    def resume(self):
        if self.status not in {self.Status.PAUSED, self.Status.PENDING}:
            return
        if not self.started_at:
            self.started_at = timezone.now()
        if not self.timer_started_at:
            self.timer_started_at = timezone.now()
        self.status = self.Status.IN_PROGRESS
        self.save(update_fields=["started_at", "timer_started_at", "status"])

    def complete(self):
        self._commit_running_time()
        self.completed_at = timezone.now()
        self.status = self.Status.COMPLETED
        self.save(
            update_fields=[
                "completed_at",
                "timer_started_at",
                "status",
                "total_tracked_seconds",
            ]
        )

    def cancel(self):
        self._commit_running_time()
        self.status = self.Status.CANCELLED
        self.save(update_fields=["timer_started_at", "status", "total_tracked_seconds"])

    def __str__(self):
        return f"[{self.project}] {self.name}"
