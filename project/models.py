from __future__ import annotations
from typing import Any

from django.contrib.contenttypes.fields import GenericRelation
from django.contrib.postgres.fields import ArrayField
from django.db import models, transaction
from django.dispatch import receiver
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from app.utils.mixins.models import CodeModelMixin, ModelManager
from library.models import Asset
from notification.admin import Notification
from user.constants import UserRoleChoices
from user.models import ModelMixin, User
from project.constants import (
    DecorationMethodChoices,
    ProjectComplexityChoices,
    ProjectDeliveryMethodChoices,
    ProjectStatusChoices,
    ProjectWorkTypeChoices,
    TaskStatusChoices,
)

import re

USER_MODEL = "user.User"


class ProjectModelManager(ModelManager):
    def get_queryset(self):
        return super().get_queryset().filter(parent__isnull=True)


class MerchandiseOrderManager(ProjectModelManager):
    def get_queryset(self):
        return (
            super()
            .get_queryset()
            .filter(
                work_type__in=ProjectWorkTypeChoices.get_merchandise_order_choices()
            )
        )


class SubTaskManager(ModelManager):
    def get_queryset(self):
        return super().get_queryset().filter(parent__isnull=False)


class Project(ModelMixin):
    """
    This is the Project/ProjectRequest/Sub-Project Request model.

    A project is a request for work that needs to be completed. It can have multiple sub-projects and can be assigned to one or more users.
    Client might request for a new feature or enhancement to an existing project- populating `parent` field.
    """

    _old_status = ""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        if self.pk:
            self._old_status = self.status

    parent = models.ForeignKey(
        "self",
        on_delete=models.CASCADE,
        help_text="Request to add new feature to an existing project or revision.",
        related_name="revisions",
        blank=True,
        null=True,
    )
    client = models.ForeignKey(
        USER_MODEL,
        on_delete=models.CASCADE,
        limit_choices_to={"role": UserRoleChoices.CLIENT},
    )
    name = models.CharField(max_length=255)
    code = models.CharField(max_length=24, unique=True, null=True, blank=True)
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
    status = models.CharField(
        choices=ProjectStatusChoices.choices,
        default=ProjectStatusChoices.PENDING,
        max_length=32,
    )

    pending_at = models.DateTimeField(
        blank=True,
        null=True,
        help_text="Time when the task is created by the client",
    )
    owner_approved_at = models.DateTimeField(
        blank=True,
        null=True,
        help_text="Time when the owner marks this task as approved",
    )
    in_progress_at = models.DateTimeField(blank=True, null=True)
    review_at = models.DateTimeField(blank=True, null=True)
    revision_at = models.DateTimeField(blank=True, null=True)
    approved_at = models.DateTimeField(blank=True, null=True)
    completed_at = models.DateTimeField(blank=True, null=True)
    cancelled_at = models.DateTimeField(blank=True, null=True)

    work_type = models.CharField(
        blank=True,
        choices=ProjectWorkTypeChoices.choices,
        max_length=100,
    )

    # merchandise specific fields

    quantity = models.IntegerField(null=True, blank=True)
    decoration_method = models.CharField(
        max_length=255, blank=True, default="", choices=DecorationMethodChoices.choices
    )
    sizes = ArrayField(
        base_field=models.CharField(max_length=255),
        size=None,
        blank=True,
        default=list,
    )
    delivery_method = models.CharField(
        max_length=8,
        default="",
        blank=True,
        choices=ProjectDeliveryMethodChoices.choices,
    )
    ship_to_name = models.CharField(max_length=255, blank=True, default="")
    ship_to_address = models.TextField(default="", blank=True)

    assets = GenericRelation("library.Asset", related_query_name="projects")

    def generate_code(self):
        client_initial = "".join(i[0].upper() for i in self.client.name.split(" "))[:2]

        with transaction.atomic():
            # Lock relevant rows to prevent race conditions
            last_entry = (
                Project.objects.select_for_update()
                .filter(code__startswith=client_initial)
                .order_by("-code")
                .first()
            )

            if last_entry:
                last_code = last_entry.code
                num_str = re.search(r"\d+", last_code).group()
                num_int = int(num_str) + 1
            else:
                num_int = 1

            # Ensure consistent zero-padding
            new_code = f"{client_initial}{num_int:0{self.zfill_width}d}"

            # Double-check uniqueness (in rare cases of concurrent insert)
            while Project.objects.filter(code=new_code).exists():
                num_int += 1
                new_code = f"{client_initial}{num_int:0{self.zfill_width}d}"

            return new_code

    def clean_code(self, value):
        if not value:
            value = self.generate_code()
        return value

    def clean_status(self, value):
        if value != self._old_status:
            if self.updated_by:
                if (
                    self.updated_by.role == UserRoleChoices.CLIENT
                    and self.status
                    not in [
                        ProjectStatusChoices.PENDING,
                        ProjectStatusChoices.REVIEW,
                    ]
                ):
                    raise ValidationError("Invalid status transition for client.")
        return value

    def __str__(self):
        return self.name

    @property
    def has_status_changed(self):
        return self._old_status != self.status

    def notify_on_status_change(self):
        messages = {
            ProjectStatusChoices.PENDING: {
                UserRoleChoices.CLIENT: f"Your request for {self.name} has been added to the system.",
                UserRoleChoices.OWNER: f"{self.client.name} has added a new request.",
                UserRoleChoices.PROJECT_MANAGER: f"New request added for {self.name}. Please review.",
            },
            ProjectStatusChoices.REVIEW: {
                UserRoleChoices.CLIENT: f"Please review your request for {self.name}.",
            },
            ProjectStatusChoices.COMPLETED: {
                UserRoleChoices.PROJECT_MANAGER: f"{self.name} is marked as completed",
            },
        }
        if self.has_status_changed:
            if role_messages := messages.get(self.status, {}):
                for role, message in role_messages.items():
                    notification = Notification.objects.create(
                        title=f"Status Update for {self.name}",
                        message=message,
                        content_object=self,
                    )
                    if role == UserRoleChoices.CLIENT:
                        user = self.client
                        notification.recipients.set([user])
                    else:
                        users = User.objects.filter(role=role)
                        notification.recipients.set(users)


class MerchandiseOrder(Project):
    objects = MerchandiseOrderManager()

    class Meta:
        proxy = True


class Task(CodeModelMixin):
    """Work item assigned within a project with built-in timer (no membership or sessions table)."""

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
        help_text="Task assigned to",
    )
    assigned_by = models.ForeignKey(
        USER_MODEL,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="tasks_assigned",
        help_text="Task assigned by",
    )

    # Scheduling / lifecycle
    due_at = models.DateTimeField(blank=True, null=True)
    started_at = models.DateTimeField(blank=True, null=True)
    completed_at = models.DateTimeField(blank=True, null=True)
    status = models.CharField(
        max_length=32,
        choices=TaskStatusChoices.choices,
        default=TaskStatusChoices.PENDING,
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
    is_ai_generated = models.BooleanField(
        default=False,
        help_text="Indicates whether the task was generated by AI",
    )

    # AI Suggestion fields (for PM review/approval workflow)
    class AISuggestionStatus(models.TextChoices):
        NONE = "none", "None"
        PENDING = "pending", "Pending Review"
        ACCEPTED = "accepted", "Accepted"
        REJECTED = "rejected", "Rejected"

    ai_suggestion_status = models.CharField(
        max_length=32,
        choices=AISuggestionStatus.choices,
        default=AISuggestionStatus.NONE,
        help_text="Status of AI-suggested changes awaiting PM approval",
    )
    ai_suggested_name = models.CharField(
        max_length=255,
        blank=True,
        default="",
        help_text="AI-suggested task name (pending PM approval)",
    )
    ai_suggested_description = models.TextField(
        blank=True,
        default="",
        help_text="AI-suggested task description (pending PM approval)",
    )
    ai_suggested_priority = models.PositiveSmallIntegerField(
        blank=True, null=True, help_text="AI-suggested priority (pending PM approval)"
    )
    ai_suggestion_created_at = models.DateTimeField(
        blank=True, null=True, help_text="Timestamp when AI made the suggestion"
    )
    ai_suggestion_reason = models.TextField(
        blank=True, default="", help_text="AI's reasoning for the suggested changes"
    )

    class Meta:
        indexes = [
            models.Index(fields=["project", "status"]),
            models.Index(fields=["assignee"]),
            models.Index(fields=["due_at"]),
        ]

    @property
    def is_active(self) -> bool:
        return self.status in {TaskStatusChoices.IN_PROGRESS, TaskStatusChoices.PAUSED}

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
        self.status = TaskStatusChoices.IN_PROGRESS
        self.save(
            update_fields=[
                "started_at",
                "timer_started_at",
                "status",
                "total_tracked_seconds",
            ]
        )

    def pause(self):
        if self.status != TaskStatusChoices.IN_PROGRESS:
            return
        self._commit_running_time()
        self.status = TaskStatusChoices.PAUSED
        self.save(update_fields=["timer_started_at", "status", "total_tracked_seconds"])

    def resume(self):
        if self.status not in {TaskStatusChoices.PAUSED, TaskStatusChoices.PENDING}:
            return
        if not self.started_at:
            self.started_at = timezone.now()
        if not self.timer_started_at:
            self.timer_started_at = timezone.now()
        self.status = TaskStatusChoices.IN_PROGRESS
        self.save(update_fields=["started_at", "timer_started_at", "status"])

    def complete(self):
        self._commit_running_time()
        self.completed_at = timezone.now()
        self.status = TaskStatusChoices.COMPLETED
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
        self.status = TaskStatusChoices.CANCELLED
        self.save(update_fields=["timer_started_at", "status", "total_tracked_seconds"])

    def accept_ai_suggestion(self):
        """Accept AI-suggested changes and apply them to the task."""
        if self.ai_suggestion_status != self.AISuggestionStatus.PENDING:
            return False

        # Apply suggestions to actual fields
        if self.ai_suggested_name:
            self.name = self.ai_suggested_name
        if self.ai_suggested_description:
            self.description = self.ai_suggested_description
        if self.ai_suggested_priority is not None:
            self.priority = self.ai_suggested_priority

        # Clear suggestion fields
        self.ai_suggestion_status = self.AISuggestionStatus.ACCEPTED
        self.ai_suggested_name = ""
        self.ai_suggested_description = ""
        self.ai_suggested_priority = None
        self.ai_suggestion_reason = ""

        # Move task to pending status after approval
        self.status = TaskStatusChoices.PENDING

        self.save()
        return True

    def reject_ai_suggestion(self):
        """Reject AI-suggested changes and clear suggestion fields."""
        if self.ai_suggestion_status != self.AISuggestionStatus.PENDING:
            return False

        # Clear all suggestion fields
        self.ai_suggestion_status = self.AISuggestionStatus.REJECTED
        self.ai_suggested_name = ""
        self.ai_suggested_description = ""
        self.ai_suggested_priority = None
        self.ai_suggestion_created_at = None
        self.ai_suggestion_reason = ""

        # Move task back to pending or keep current status
        if self.status == TaskStatusChoices.AWAITING_APPROVAL:
            self.status = TaskStatusChoices.PENDING

        self.save()
        return True

    def __str__(self):
        return f"[{self.project}] {self.name}"


class SubTask(Task):
    objects = SubTaskManager()

    class Meta:
        proxy = True

    def save(self, *args, **kwargs) -> None:
        self.project = self.parent.project
        return super().save(*args, **kwargs)


class TaskAsset(ModelMixin):
    """
    A model to link a task with an asset. This can be used to track files that are part of the task or submitted by the assignee.
    """

    class EntryTypeChoice(models.TextChoices):
        """
        The type of file for this task. It can be either a file submitted by the assignee and a file that is part of the task itself.
        """

        TASK = "task", "Task File"
        SUBMISSION = "submission", "Submission"

    task = models.ForeignKey(Task, on_delete=models.CASCADE)
    asset = models.ForeignKey(Asset, on_delete=models.CASCADE)
    entry_type = models.CharField(
        max_length=16,
        choices=EntryTypeChoice.choices,
        default=EntryTypeChoice.TASK,
    )


class ProjectStatusTracking(ModelMixin):
    project = models.ForeignKey(Project, on_delete=models.CASCADE)
    old_status = models.CharField(
        choices=ProjectStatusChoices.choices, max_length=32, blank=True, default=""
    )

    new_status = models.CharField(
        choices=ProjectStatusChoices.choices,
        max_length=32,
    )


@receiver(models.signals.pre_save, sender=Project)
def add_project_status_timing(sender, instance, *args, **kwargs):
    # populate the status at fields (<status>_at) before saving.
    if instance.status != instance._old_status:
        setattr(instance, f"{instance.status}_at", timezone.now())


@receiver(models.signals.post_save, sender=Project)
def add_project_status_tracking(sender, instance: Project, created, **kwargs):
    if instance.status != instance._old_status:
        ProjectStatusTracking.objects.create(
            project=instance,
            old_status=instance._old_status,
            new_status=instance.status,
        )
        instance.notify_on_status_change()
