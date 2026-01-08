from django.db import models


class ProjectComplexityChoices(models.TextChoices):
    SIMPLE = "simple", "Simple"
    MEDIUM = "medium", "Medium"
    COMPLEX = "complex", "Complex"


class ProjectStatusChoices(models.TextChoices):
    # --- Initial Phase ---
    PENDING = "pending", "Awaiting Owner Approval"  # submitted, pending owner approval
    APPROVED_BY_OWNER = "owner_approved", "Approved by Owner"  # approved to begin setup

    # --- Execution Phase ---
    IN_PROGRESS = "in_progress", "In Progress"
    ON_HOLD = "on_hold", "On Hold"  # temporarily paused by PM or client

    # --- Review Phase ---
    REVIEW = "review", "Awaiting Client Review"
    REVISION = "revision", "Revisions Required"
    APPROVED = "approved", "Approved by Client"

    # --- Final Phase ---
    COMPLETED = "completed", "Completed"
    CANCELLED = "cancelled", "Cancelled"
    ARCHIVED = "archived", "Archived"  # finalized and stored (optional final state)


class TaskStatusChoices(models.TextChoices):
    """
    AWAITING_APPROVAL → PENDING → IN_PROGRESS
    ↳ BLOCKED / PAUSED (optional)
    → SUBMITTED → REVIEW → REVISIONS_REQUIRED (loop)
    → COMPLETED → ARCHIVED
    """

    # --- Pre-Work / Approval ---
    AWAITING_APPROVAL = (
        "awaiting_approval",
        "Awaiting PM Approval",
    )  # waiting for PM approval before work starts

    # --- Active Work ---
    PENDING = "pending", "Pending"  # approved but not yet started
    IN_PROGRESS = "in_progress", "In Progress"  # work is actively being done
    BLOCKED = "blocked", "Blocked"  # halted due to dependency or issue
    PAUSED = "paused", "Paused"  # temporarily paused by PM or assignee

    # --- Submission & Review ---
    SUBMITTED = "submitted", "Submitted"  # completed by assignee, pending review
    REVIEW = "review", "Awaiting Client Review"  # client review phase
    REVISIONS_REQUIRED = (
        "revisions_required",
        "Revisions Required",
    )  # feedback received, needs rework

    # --- Final States ---
    COMPLETED = "completed", "Completed"  # fully done and approved
    CANCELLED = "cancelled", "Cancelled"  # task intentionally cancelled
    ARCHIVED = "archived", "Archived"  # finalized and stored


# Maximum allowed depth for task subtasks. 0 means no subtasks; 1 means one level, etc.
MAX_SUBTASK_DEPTH = 2


class TaskAssetEntryTypeChoices(models.TextChoices):
    """
    The type of file for this task. It can be either a file submitted by the assignee and a file that is part of the task itself.
    """

    TASK = "task", "Task File"
    SUBMISSION = "submission", "Submission"


class ShippingMethodChoices(models.TextChoices):
    PICKUP = "pickup", "Pickup"
    COURIER = "courier", "Courier"


class ProjectProposalStatusChoices(models.TextChoices):
    PENDING = "pending", "Pending Client Review"
    APPROVED = "approved", "Approved by Client"
    REJECTED = "rejected", "Rejected by Client"
    REVIEW = "review", "Review Requested by Client"
