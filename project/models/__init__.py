from __future__ import annotations
from decimal import Decimal
from typing import Any

from django.contrib.contenttypes.fields import GenericRelation
from django.db import models, transaction
from django.db.models.signals import m2m_changed
from django.dispatch import receiver
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from app.utils.mixins.models import CodeModelMixin, ModelManager
from library.models import Asset
from notification.admin import Notification
from user.constants import UserRoleChoices
from user.models import ModelMixin, User
from project.constants import (
    ProjectComplexityChoices,
    ProjectStatusChoices,
    TaskAssetEntryTypeChoices,
    TaskStatusChoices,
)
from project.models.utils import *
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
            .filter(work_type__category=WorkType.Category.MERCHANDISE)
        )


class SubTaskManager(ModelManager):
    def get_queryset(self):
        return super().get_queryset().filter(parent__isnull=False)


class TaskRevisionManager(ModelManager):
    def get_queryset(self):
        return super().get_queryset().filter(parent_version__isnull=False)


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
    on_hold_at = models.DateTimeField(blank=True, null=True)
    review_at = models.DateTimeField(blank=True, null=True)
    revision_at = models.DateTimeField(blank=True, null=True)
    approved_at = models.DateTimeField(blank=True, null=True)
    completed_at = models.DateTimeField(blank=True, null=True)
    cancelled_at = models.DateTimeField(blank=True, null=True)
    archived_at = models.DateTimeField(blank=True, null=True)

    work_type = models.ForeignKey(
        WorkType,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="projects",
    )

    merch_item = models.ForeignKey(
        MerchItem,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="projects",
    )

    # merchandise specific fields

    quantity = models.IntegerField(null=True, blank=True)
    decoration_method = models.ForeignKey(
        DecorationMethod,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="projects",
    )
    sizes = models.ManyToManyField(
        MerchSizeOption,
        blank=True,
        related_name="projects",
    )
    minimum_order_quantity = models.PositiveIntegerField(
        default=0,
        help_text="Auto-calculated sum of MOQs from selected size options.",
    )
    delivery_method = models.ForeignKey(
        DeliveryMethod,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="projects",
    )
    ship_to_name = models.CharField(max_length=255, blank=True, default="")
    ship_to_address = models.TextField(default="", blank=True)

    assets = GenericRelation("library.Asset", related_query_name="projects")

    num_allowed_task_revisions = models.PositiveSmallIntegerField(
        default=0, help_text="Number of revisions allowed for this project"
    )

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
                num_str = re.search(r"\d+", last_code or "").group()
                num_int = int(num_str) + 1 if num_str else 1
            else:
                num_int = 1

            # Ensure consistent zero-padding
            new_code = f"{client_initial}{num_int:0{3}d}"

            # Double-check uniqueness (in rare cases of concurrent insert)
            while Project.objects.filter(code=new_code).exists():
                num_int += 1
                new_code = f"{client_initial}{num_int:0{3}d}"

            return new_code

    def clean_code(self, value):
        if not value:
            value = self.generate_code()
        return value

    def __str__(self):
        return self.name

    @property
    def has_status_changed(self):
        return self._old_status != self.status

    @property
    def count_used_task_revisions(self):
        return (
            Project.objects.filter(id=self.pk)
            .aggregate(total_revision_count=models.Count("tasks__revisions"))
            .get("total_revision_count", 0)
        )

    def calculate_minimum_order_quantity(self) -> int:
        if not self.pk:
            return 0
        return sum(self.sizes.values_list("minimum_order_quantity", flat=True))

    def clean(self):
        super().clean()
        if (
            self.quantity is not None
            and self.minimum_order_quantity
            and self.quantity < self.minimum_order_quantity
        ):
            raise ValidationError(
                {
                    "quantity": (
                        "Quantity must meet or exceed the total MOQ of the selected sizes "
                        f"({self.minimum_order_quantity})."
                    )
                }
            )


class MerchandiseOrder(Project):
    objects = MerchandiseOrderManager()

    class Meta:
        proxy = True


def _update_project_moq(instance: Project):
    required_qty = instance.calculate_minimum_order_quantity()
    if instance.minimum_order_quantity != required_qty:
        Project.objects.filter(pk=instance.pk).update(
            minimum_order_quantity=required_qty
        )
        instance.minimum_order_quantity = required_qty
    return required_qty


@receiver(m2m_changed, sender=Project.sizes.through)
def project_sizes_changed(sender, instance: Project, action, **kwargs):
    if action not in {"post_add", "post_remove", "post_clear"}:
        return
    if not instance.pk:
        return
    required_qty = _update_project_moq(instance)
    if (
        instance.quantity is not None
        and required_qty
        and instance.quantity < required_qty
    ):
        raise ValidationError(
            {
                "quantity": (
                    "Quantity must meet or exceed the total MOQ of the selected sizes "
                    f"({required_qty})."
                )
            }
        )


class Task(ModelMixin):
    """Work item assigned within a project with built-in timer (no membership or sessions table)."""

    _old_assignee = None
    _old_status = None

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

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="tasks")
    name = models.CharField(max_length=255)
    description = models.TextField(blank=True, default="")

    # Hierarchy (optional): allow sub‑tasks
    parent = models.ForeignKey(
        "self", on_delete=models.CASCADE, blank=True, null=True, related_name="subtasks"
    )
    depends_on = models.ForeignKey(
        "self",
        on_delete=models.SET_NULL,
        help_text="Must complete the dependent task before start this one",
        null=True,
        blank=True,
        related_name="dependent_tasks",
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

    status = models.CharField(
        max_length=32,
        choices=TaskStatusChoices.choices,
        default=TaskStatusChoices.PENDING,
    )
    priority = models.PositiveSmallIntegerField(
        default=3, help_text="1=highest, 5=lowest"
    )

    parent_version = models.ForeignKey(
        "self",
        on_delete=models.CASCADE,
        related_name="revisions",
        blank=True,
        null=True,
        help_text="Version of the task that this is a revision of",
    )

    # --- Timestamp fields for each major state ---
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

    class Meta:
        indexes = [
            models.Index(fields=["project", "status"]),
            models.Index(fields=["assignee"]),
            models.Index(fields=["due_at"]),
        ]

    def clean_status(self, value):
        # if the status is changing, set the new status at timestamp
        # if the status is not changing, do nothing
        # if the status is changing from a non-pending status to a pending status, set the new status at timestamp
        if value != self._old_status:
            if not getattr(self, f"{value}_at"):
                setattr(self, f"{value}_at", timezone.now())
        return value

    def clean(self):
        super().clean()

        if self.depends_on_id and self.depends_on_id == self.pk:
            raise ValidationError("A task cannot depend on itself.")

        if (
            self.depends_on
            and self.dependent_status
            and self.status
            not in {
                TaskStatusChoices.PENDING,
                TaskStatusChoices.AWAITING_APPROVAL,
            }
            and self.depends_on.status != self.dependent_status
        ):
            dependent_status_display = self.get_dependent_status_display()
            current_status_display = self.depends_on.get_status_display()
            raise ValidationError(
                f"Cannot set status to {self.get_status_display()} until "
                f"{self.depends_on} reaches {dependent_status_display} "
                f"(current status: {current_status_display})."
            )

    @property
    def is_active(self) -> bool:
        return self.status in {TaskStatusChoices.IN_PROGRESS, TaskStatusChoices.PAUSED}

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


class TaskRevision(Task):
    objects = TaskRevisionManager()

    class Meta:
        proxy = True

    def save(self, *args, **kwargs) -> None:
        is_new = self.pk is None

        if not self.parent_version_id:
            raise ValueError("Task revision must have a parent task.")

        if is_new:
            project = self.parent_version.project
            num_allowed_revision = project.num_allowed_task_revisions
            if num_allowed_revision <= project.count_used_task_revisions:
                raise ValueError("No more revisions allowed for this project.")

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


class ProjectStatusTracking(ModelMixin):
    project = models.ForeignKey(Project, on_delete=models.CASCADE)
    old_status = models.CharField(
        choices=ProjectStatusChoices.choices, max_length=32, blank=True, default=""
    )

    new_status = models.CharField(
        choices=ProjectStatusChoices.choices,
        max_length=32,
    )
    comment = models.TextField(blank=True, default="")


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


class ProjectAsset(ModelMixin):
    """
    Tag a asset with the project.
    Scenario: A client might want to add example of their previous work to the new project request. This model will help track that.
    """

    project = models.ForeignKey(Project, on_delete=models.CASCADE)
    asset = models.ForeignKey(Asset, on_delete=models.CASCADE)
    details = models.TextField(blank=True, default="")


class ProjectProposal(ModelMixin):
    project = models.ForeignKey(Project, on_delete=models.CASCADE)
    estimated_cost = models.DecimalField(
        max_digits=16, decimal_places=2, default=Decimal(0)
    )
    url = models.URLField()
