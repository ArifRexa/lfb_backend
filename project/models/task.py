from datetime import timedelta
from typing import Any
from django.contrib.postgres.indexes import GinIndex
from django.contrib.postgres.search import SearchVector
from django.contrib.contenttypes.fields import GenericForeignKey, GenericRelation
from django.contrib.contenttypes.models import ContentType
from django.db import models
from django.utils.html import strip_tags
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from app.utils.mixins.models import ModelManager, NameModelMixin
from library.models import Asset
from project.models import Project
from user.models import ModelMixin
from project.constants import (
    MAX_SUBTASK_DEPTH,
    ProductionStageChoices,
    ProjectStatusChoices,
    TaskAssetEntryTypeChoices,
    TaskComplexityChoices,
    TaskRecurrenceFrequencyChoices,
    TaskRecurrenceStatusChoices,
    TaskRecurrenceUnitChoices,
    TaskStatusChoices,
    TaskTypeChoices,
)
from bs4 import BeautifulSoup, MarkupResemblesLocatorWarning
import warnings
from django.db.models import Q

warnings.filterwarnings("ignore", category=MarkupResemblesLocatorWarning)


USER_MODEL = "user.User"


class SubTaskManager(ModelManager):
    def get_queryset(self):
        # exclude archived and inactive tasks
        return (
            super()
            .get_queryset()
            .exclude(Q(status=TaskStatusChoices.ARCHIVED) | Q(is_active=False))
            .filter(parent__isnull=False)
        )


class TaskRevisionManager(ModelManager):
    def get_queryset(self):
        return super().get_queryset().filter(parent_version__isnull=False)


class TaskModelManager(ModelManager):
    def get_queryset(self):
        return (
            super()
            .get_queryset()
            .exclude(Q(status=TaskStatusChoices.ARCHIVED) | Q(is_active=False))
        )


class TaskArchiveManager(ModelManager):
    def get_queryset(self):
        return super().get_queryset().filter(status=TaskStatusChoices.ARCHIVED)


class Timer(models.Model):
    is_timer_billable = models.BooleanField(
        default=False, help_text="whether the task is billable"
    )
    timer_started_at = models.DateTimeField(null=True, blank=True)
    timer_elapsed = models.DurationField(default=timedelta)
    is_timer_running = models.BooleanField(default=False)

    class Meta:
        abstract = True

    def start_tracker(self):
        if not self.is_timer_running:
            self.timer_started_at = timezone.now()
            self.is_timer_running = True
            self.save()

    def stop_tracker(self):
        if self.is_timer_running and self.timer_started_at:
            now = timezone.now()
            elapsed = now - self.timer_started_at
            self.timer_elapsed += elapsed
            self.timer_started_at = None
            self.is_timer_running = False
            super().save(
                update_fields=["timer_started_at", "timer_elapsed", "is_timer_running"]
            )

    def total_tracked_minutes(self):
        return int(self.timer_elapsed.total_seconds() // 60)


class Section(NameModelMixin):
    project = models.ForeignKey(
        Project,
        on_delete=models.CASCADE,
        related_name="sections",
        null=True,
        blank=True,
    )
    priority = models.PositiveSmallIntegerField(
        default=3, help_text="1=highest, 5=lowest", null=True, blank=True
    )

    class Meta:
        indexes = [
            models.Index(fields=["project"]),
        ]


class Task(ModelMixin, Timer):
    """Work item assigned within a project with built-in timer (no membership or sessions table)."""

    _old_assignee = None
    _old_status = None
    _old_due_at = None
    _old_is_billable = None

    class AISuggestionStatus(models.TextChoices):
        NONE = "none", "None"
        PENDING = "pending", "Pending Review"
        ACCEPTED = "accepted", "Accepted"
        REJECTED = "rejected", "Rejected"

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        if self.pk:
            self._old_assignee = self.assignee
            self._old_status = self.status
            self._old_due_at = self.due_at
            self._old_is_billable = self.is_billable
            self._old_parent_id = self.parent_id
            self._old_production_stage = self.production_stage

    project = models.ForeignKey(
        Project,
        on_delete=models.CASCADE,
        related_name="tasks",
        null=True,
        blank=True,
        db_index=True,
    )
    name = models.CharField(max_length=255, db_index=True)
    description = models.TextField(blank=True, default="")
    description_text = models.TextField(blank=True, default="", editable=False)
    section = models.ForeignKey(
        Section,
        on_delete=models.SET_NULL,
        related_name="tasks",
        null=True,
        blank=True,
        db_index=True,
    )

    # Hierarchy (optional): allow sub‑tasks
    parent = models.ForeignKey(
        "self",
        on_delete=models.CASCADE,
        blank=True,
        null=True,
        related_name="subtasks",
        db_index=True,
    )
    depends_on = models.ForeignKey(
        "self",
        on_delete=models.SET_NULL,
        help_text="Must complete the dependent task before start this one",
        null=True,
        blank=True,
        related_name="dependent_tasks",
        db_index=True,
    )
    dependent_status = models.CharField(
        max_length=32,
        choices=TaskStatusChoices.choices,
        default="",
        blank=True,
        help_text="Status of dependent task to reach before starting this one",
        db_comment="Status of dependent task to reach before starting this one",
    )
    # Assignment
    assignee = models.ForeignKey(
        USER_MODEL,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="assigned_tasks",
        help_text="Task assigned to",
        db_index=True,
    )
    assigned_by = models.ForeignKey(
        USER_MODEL,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="tasks_assigned",
        help_text="Task assigned by",
        db_index=True,
    )

    # Scheduling / lifecycle
    start_at = models.DateTimeField(blank=True, null=True)
    due_at = models.DateTimeField(
        blank=True,
        null=True,
        db_index=True,
    )

    status = models.CharField(
        max_length=32,
        choices=TaskStatusChoices.choices,
        default=TaskStatusChoices.PENDING,
        db_index=True,
    )
    priority = models.PositiveSmallIntegerField(
        default=3, help_text="1=highest, 5=lowest", db_index=True
    )

    parent_version = models.ForeignKey(
        "self",
        on_delete=models.CASCADE,
        related_name="revisions",
        blank=True,
        null=True,
        help_text="Version of the task that this is a revision of",
        db_index=True,
    )

    # --- Timestamp fields for each major state ---
    draft_at = models.DateTimeField(null=True, blank=True)
    awaiting_approval_at = models.DateTimeField(null=True, blank=True)
    pending_at = models.DateTimeField(null=True, blank=True)
    in_progress_at = models.DateTimeField(null=True, blank=True)
    blocked_at = models.DateTimeField(null=True, blank=True)
    paused_at = models.DateTimeField(null=True, blank=True)
    submitted_at = models.DateTimeField(null=True, blank=True)
    review_at = models.DateTimeField(null=True, blank=True)
    revisions_required_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)
    archived_at = models.DateTimeField(null=True, blank=True)

    # AI Suggestion fields (for PM review/approval workflow)
    is_ai_generated = models.BooleanField(
        default=False,
        help_text="Indicates whether the task was generated by AI",
    )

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

    purchase_order = models.ForeignKey(
        to="purchase_order.order",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="tasks",
    )
    customer_order = models.ForeignKey(
        to="client.order",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="tasks",
    )
    billing = models.ForeignKey(
        to="billing.bill",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="tasks",
    )

    shipment = models.ForeignKey(
        to="client.Shipment",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="tasks",
    )

    # Production pipeline stage — only populated on tasks linked to a PO (Jana's production tasks)
    # Completely separate from `status`; does not affect clean_status or existing workflow.
    production_stage = models.CharField(
        max_length=32,
        choices=ProductionStageChoices.choices,
        null=True,
        blank=True,
        db_index=True,
        help_text="Production pipeline stage (only set on tasks with a linked purchase order)",
    )
    production_stage_updated_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="When production_stage was last changed",
    )

    is_billable = models.BooleanField(
        default=False, help_text="if the task is ready for billing."
    )
    order = models.PositiveIntegerField(
        default=0, help_text="Order of the task in the list"
    )

    # Recurrence: set on generated instances, pointing back to the schedule
    # that created them. The template task itself is linked via
    # `TaskRecurrence.template_task` (reverse accessor: `recurrence`).
    recurrence_source = models.ForeignKey(
        "project.TaskRecurrence",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="instances",
        db_index=True,
        help_text="The recurrence schedule that generated this task instance",
    )

    # @property
    # def needs_billing(self) -> bool:
    #     return (
    #         getattr(self, "is_billable", False)
    #         and not self.is_timer_billable
    #         and self.invoice_item_id is None
    #     )

    # Throttle / workload fields
    estimated_hours = models.DecimalField(
        max_digits=8,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Estimated hours. Auto-populated on creation; human-overridable.",
    )
    task_type = models.CharField(
        max_length=32,
        choices=TaskTypeChoices.choices,
        null=True,
        blank=True,
        db_index=True,
        help_text="Work category. Auto-inferred on creation via infer_task_type().",
    )
    complexity = models.CharField(
        max_length=16,
        choices=TaskComplexityChoices.choices,
        null=True,
        blank=True,
        help_text="Simple / medium / complex. Auto-inferred via infer_complexity().",
    )
    block_frees_capacity = models.BooleanField(
        default=False,
        help_text=(
            "True = this blocked task frees the assignee's capacity "
            "Set by infer_block_frees_capacity(). "
            "Blocked tasks with this flag are excluded from utilisation sums."
        ),
    )

    objects: TaskModelManager = TaskModelManager()

    class Meta:
        ordering = ["-id"]
        indexes = [
            GinIndex(
                SearchVector("name", weight="A", config="simple")
                + SearchVector("description_text", weight="B", config="simple"),
                name="task_fts_gin_idx",
            ),
            GinIndex(
                fields=["name"],
                opclasses=["gin_trgm_ops"],
                name="task_name_trgm_idx",
            ),
            GinIndex(
                fields=["description_text"],
                opclasses=["gin_trgm_ops"],
                name="task_desc_trgm_idx",
            ),
        ]

    def _ensure_dependent_task_reached_the_dependent_status(self):
        if self.depends_on and self.dependent_status:
            if not getattr(self.depends_on, f"{self.dependent_status}_at"):
                raise ValidationError(
                    f'Dependent Task: "{self.depends_on.name}" must reach "{self.get_dependent_status_display()}" before Completing this Task.'
                )

    def clean_status(self, value):
        # if the status is changing, set the new status at timestamp
        # if the status is not changing, do nothing
        # if the status is changing from a non-pending status to a pending status, set the new status at timestamp

        if value != self._old_status:
            if not getattr(self, f"{value}_at"):
                setattr(self, f"{value}_at", timezone.now())
            # * keep the below code. we might have to restore that again
            # if self.project and self.project.status == ProjectStatusChoices.PENDING:
            #     # if associated project is still pending, not allowing status to be changed.
            #     raise ValidationError(
            #         "The associated project has not been approved by LFB"
            #     )
            if self.status == TaskStatusChoices.COMPLETED:
                self._ensure_dependent_task_reached_the_dependent_status()
        return value

    def clean_assigned_by(self, value):
        if not self.pk and not value:
            return self.created_by
        return value

    def clean(self):
        super().clean()

        if self.parent_id and (not self.pk or self.parent_id != self._old_parent_id):
            max_depth = MAX_SUBTASK_DEPTH
            depth = self._get_parent_depth()
            if depth > max_depth:
                raise ValidationError(f"Maximum subtask depth of {max_depth} exceeded.")

        if self.depends_on_id:
            if self.depends_on_id == self.pk:
                raise ValidationError("A task cannot depend on itself.")
            elif self.parent and self.depends_on_id == self.parent.depends_on_id:
                raise ValidationError("A task cannot depend on its parent.")

    @property
    def has_status_changed(self):
        return self._old_status != self.status

    def _get_parent_depth(self) -> int:
        depth = 0
        parent = self.parent
        seen: set[int] = set()

        while parent is not None:
            if parent.pk is not None:
                if parent.pk in seen:
                    raise ValidationError("Task parent hierarchy contains a cycle.")
                seen.add(parent.pk)

            depth += 1
            parent = parent.parent

        return depth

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
        return f"[{self.project or 'NP'}] {self.name}"

    def save(self, *args, **kwargs):
        self.description_text = " ".join(
            BeautifulSoup(self.description, "html.parser").stripped_strings
        )
        # Auto-timestamp production_stage changes
        if self.pk and hasattr(self, "_old_production_stage"):
            if self._old_production_stage != self.production_stage:
                self.production_stage_updated_at = timezone.now()
        elif not self.pk and self.production_stage:
            self.production_stage_updated_at = timezone.now()

        # Throttle A2: auto-populate estimation fields on new tasks only.
        # Null-only — never overwrite human- or caller-supplied values.
        if self.pk is None:
            from ai_agents.services.estimation import apply_estimation_fields

            mutated = apply_estimation_fields(self)
            update_fields = kwargs.get("update_fields")
            if mutated and update_fields is not None:
                kwargs["update_fields"] = list(set(update_fields) | set(mutated))

        # Throttle A7: blocked capacity inference
        from project.constants import TaskStatusChoices
        from project.services.task_blocking import infer_block_frees_capacity

        if self.status == TaskStatusChoices.BLOCKED and (
            self.pk is not None
            and self._old_status != TaskStatusChoices.BLOCKED
        ):
            reason = getattr(self, "_blocking_reason", "") or ""
            self.block_frees_capacity = infer_block_frees_capacity(reason)
        elif (
            self.pk is not None
            and self._old_status == TaskStatusChoices.BLOCKED
            and self.status != TaskStatusChoices.BLOCKED
        ):
            self.block_frees_capacity = False

        return super().save(*args, **kwargs)


class SubTask(Task):
    objects = SubTaskManager()

    class Meta:
        proxy = True

    def save(self, *args, **kwargs) -> None:
        self.project = self.parent.project
        return super().save(*args, **kwargs)


class TaskRevision(Task):
    objects = TaskRevisionManager()

    class Meta:
        proxy = True

    def save(self, *args, **kwargs) -> None:
        is_new = self.pk is None

        if not self.parent_version_id:
            raise ValueError("Task revision must have a parent task.")

        if is_new:
            project: Project = self.parent_version.project
            num_allowed_revision = project.num_allowed_task_revisions
            if num_allowed_revision <= project.count_used_task_revisions:
                raise ValidationError(
                    f"Maximum number of task revisions reached for this project. {project.count_used_task_revisions}/{num_allowed_revision} used."
                )

            if not self.name:
                self.name = f"[Revision] {self.parent_version.name}"
            self.assignee = self.parent_version.assignee

        if not self.project_id:
            self.project_id = self.parent_version.project_id

        previous_status = self._old_status

        super().save(*args, **kwargs)

        self._sync_parent_status(is_new=is_new, previous_status=previous_status)

    def _sync_parent_status(self, *, is_new: bool, previous_status: str | None) -> None:
        if not self.parent_version_id:
            return

        if not is_new and previous_status == self.status:
            return

        parent_task = self.parent_version

        status_mapping = {
            TaskStatusChoices.PENDING: TaskStatusChoices.REVISIONS_REQUIRED,
            TaskStatusChoices.IN_PROGRESS: TaskStatusChoices.REVISIONS_REQUIRED,
            TaskStatusChoices.BLOCKED: TaskStatusChoices.REVISIONS_REQUIRED,
            TaskStatusChoices.PAUSED: TaskStatusChoices.REVISIONS_REQUIRED,
            TaskStatusChoices.SUBMITTED: TaskStatusChoices.REVIEW,
            TaskStatusChoices.REVIEW: TaskStatusChoices.REVIEW,
            TaskStatusChoices.REVISIONS_REQUIRED: TaskStatusChoices.REVISIONS_REQUIRED,
        }

        target_status = status_mapping.get(self.status)
        if not target_status:
            return

        update_fields: list[str] = []

        if parent_task.status != target_status:
            parent_task.status = target_status
            update_fields.append("status")

        timestamp_field = f"{target_status}_at"
        if hasattr(parent_task, timestamp_field):
            current_ts = getattr(parent_task, timestamp_field)
            if not current_ts or target_status == TaskStatusChoices.REVISIONS_REQUIRED:
                setattr(parent_task, timestamp_field, timezone.now())
                update_fields.append(timestamp_field)

        if update_fields:
            parent_task.save(update_fields=list(dict.fromkeys(update_fields)))


class TimeTracker(ModelMixin):
    date = models.DateField()
    user = models.ForeignKey(
        "user.User", on_delete=models.CASCADE, related_name="time_trackers"
    )
    task = models.ForeignKey(
        Task, on_delete=models.CASCADE, related_name="user_time_trackers"
    )
    started_at = models.DateTimeField(null=True, blank=True)
    is_active = models.BooleanField(default=False)
    total_duration = models.DurationField(default=timedelta)

    def start(self):
        if not self.is_active:
            self.started_at = timezone.now()
            self.is_active = True
            self.save()

    def stop(self):
        if self.is_active and self.started_at:
            now = timezone.now()
            elapsed = now - self.started_at
            self.total_duration += elapsed

            self.started_at = None
            self.is_active = False
            self.save()

    def total_minutes(self):
        return int(self.total_duration.total_seconds() // 60)

    def __str__(self):
        return f"{self.user} - {self.date} - {self.total_minutes()} mins"


class TaskArchive(Task):
    """tasks that are archived"""

    objects: TaskArchiveManager = TaskArchiveManager()

    class Meta:
        proxy = True


class TaskComment(ModelMixin):
    task = models.ForeignKey(Task, on_delete=models.CASCADE, related_name="comments")
    comment = models.TextField()


class TaskAsset(ModelMixin):
    """
    A model to link a task with an asset. This can be used to track files that are part of the task or submitted by the assignee.
    """

    task = models.ForeignKey(Task, on_delete=models.CASCADE)
    asset = models.ForeignKey(Asset, on_delete=models.CASCADE)
    entry_type = models.CharField(
        max_length=16,
        choices=TaskAssetEntryTypeChoices.choices,
        default=TaskAssetEntryTypeChoices.TASK,
    )


class TaskStatusTracking(ModelMixin):
    task = models.ForeignKey(Task, on_delete=models.CASCADE)
    old_status = models.CharField(
        choices=TaskStatusChoices.choices, max_length=32, blank=True, default=""
    )
    new_status = models.CharField(
        choices=TaskStatusChoices.choices,
        max_length=32,
    )
    comment = models.TextField(blank=True, default="")

    old_assignee = models.ForeignKey(
        USER_MODEL,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="old_assignee_task_status_trackings",
    )
    new_assignee = models.ForeignKey(
        USER_MODEL,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="new_assignee_task_status_trackings",
    )
    old_due_at = models.DateTimeField(null=True, blank=True)
    new_due_at = models.DateTimeField(null=True, blank=True)
    old_is_billable = models.BooleanField(null=True, blank=True)
    new_is_billable = models.BooleanField(null=True, blank=True)


class TaskRecurrence(ModelMixin):
    """
    Recurrence schedule ("Repeat" toggle) for a task.

    The task the user configured repetition on is the `template_task`; every
    generated occurrence is a fresh Task cloned from the template with its
    `recurrence_source` pointing back here.
    """

    template_task = models.OneToOneField(
        Task,
        on_delete=models.CASCADE,
        related_name="recurrence",
        help_text="The task this recurrence schedule was configured on",
    )
    frequency = models.CharField(
        max_length=16,
        choices=TaskRecurrenceFrequencyChoices.choices,
        default=TaskRecurrenceFrequencyChoices.WEEKLY,
    )
    # Only meaningful when frequency == custom (e.g. every 3 weeks)
    interval = models.PositiveSmallIntegerField(
        default=1, help_text="Repeat every N units (custom frequency only)"
    )
    unit = models.CharField(
        max_length=8,
        choices=TaskRecurrenceUnitChoices.choices,
        default=TaskRecurrenceUnitChoices.WEEKS,
        help_text="Interval unit (custom frequency only)",
    )
    starts_at = models.DateTimeField(
        help_text="Anchor datetime; the first generated occurrence"
    )
    ends_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="Optional last recurring date; no instances are created after this",
    )
    status = models.CharField(
        max_length=16,
        choices=TaskRecurrenceStatusChoices.choices,
        default=TaskRecurrenceStatusChoices.ACTIVE,
        db_index=True,
    )
    next_occurrence_at = models.DateTimeField(
        null=True,
        blank=True,
        db_index=True,
        help_text="When the next instance is due to be created",
    )
    last_generated_at = models.DateTimeField(null=True, blank=True)
    count_generated = models.PositiveIntegerField(default=0)
    paused_at = models.DateTimeField(null=True, blank=True)
    stopped_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [
            models.Index(fields=["status", "next_occurrence_at"]),
        ]

    def __str__(self):
        return f"Recurrence[{self.get_frequency_display()}] of {self.template_task}"

    def clean(self):
        super().clean()
        if self.ends_at and self.starts_at and self.ends_at < self.starts_at:
            raise ValidationError(
                "Last recurring date must be after the start date."
            )
        if (
            self.frequency == TaskRecurrenceFrequencyChoices.CUSTOM
            and self.interval < 1
        ):
            raise ValidationError("Custom recurrence interval must be at least 1.")

    def pause(self):
        if self.status == TaskRecurrenceStatusChoices.ACTIVE:
            self.status = TaskRecurrenceStatusChoices.PAUSED
            self.paused_at = timezone.now()
            self.save(update_fields=["status", "paused_at", "updated_at"])

    def resume(self):
        if self.status == TaskRecurrenceStatusChoices.PAUSED:
            from project.services.task_recurrence import next_occurrence_after

            self.status = TaskRecurrenceStatusChoices.ACTIVE
            self.paused_at = None
            # Skip occurrences missed while paused instead of back-filling them
            now = timezone.now()
            occurrence = self.next_occurrence_at or self.starts_at
            while occurrence and occurrence < now:
                occurrence = next_occurrence_after(self, occurrence)
            self.next_occurrence_at = occurrence
            if self.ends_at and (occurrence is None or occurrence > self.ends_at):
                self.status = TaskRecurrenceStatusChoices.COMPLETED
                self.next_occurrence_at = None
            self.save(
                update_fields=[
                    "status",
                    "paused_at",
                    "next_occurrence_at",
                    "updated_at",
                ]
            )

    def stop(self):
        if self.status in (
            TaskRecurrenceStatusChoices.ACTIVE,
            TaskRecurrenceStatusChoices.PAUSED,
        ):
            self.status = TaskRecurrenceStatusChoices.STOPPED
            self.stopped_at = timezone.now()
            self.next_occurrence_at = None
            self.save(
                update_fields=[
                    "status",
                    "stopped_at",
                    "next_occurrence_at",
                    "updated_at",
                ]
            )


class TaskTaggedObject(NameModelMixin):
    """
    some tasks might have orders, invoices, products associated with them. this model saves those
    """

    name = models.CharField(max_length=255, blank=True, default="")
    task = models.ForeignKey(
        Task, on_delete=models.CASCADE, related_name="tagged_objects"
    )
    details = models.TextField(default="", blank=True)
    content_type = models.ForeignKey(ContentType, on_delete=models.CASCADE)
    object_id = models.PositiveIntegerField(null=True, blank=True)
    content_object = GenericForeignKey("content_type", "object_id")
