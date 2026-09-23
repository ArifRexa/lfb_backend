from django.db import models

from user.constants import UserRoleChoices

# Maximum allowed depth for task subtasks. 0 means no subtasks; 1 means one level, etc.
MAX_SUBTASK_DEPTH = 2


class ProjectComplexityChoices(models.TextChoices):
    SIMPLE = "simple", "Simple"
    MEDIUM = "medium", "Medium"
    COMPLEX = "complex", "Complex"


class ProjectStatusChoices(models.TextChoices):
    # --- Initial Phase ---
    PENDING = "pending", "Awaiting LFB Approval"  # submitted, pending owner approval
    APPROVED_BY_OWNER = "owner_approved", "Approved by LFB"  # approved to begin setup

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

    BILLABLE = "billable", "Ready to Bill"
    BILLED = "billed", "Billed"
    PAID = "paid", "Bill Paid"

    @classmethod
    def get_display(cls, value):
        return dict(cls.choices).get(value, value)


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
    PAUSED = "paused", "On Hold"  # temporarily paused by PM or assignee

    # --- Submission & Review ---
    SUBMITTED = "submitted", "Submitted"  # completed by assignee, pending review
    REVIEW = "review", "Awaiting Client Review"  # client review phase
    REVISIONS_REQUIRED = (
        "revisions_required",
        "Client Requested Review",
    )  # feedback received, needs rework

    # --- Final States ---
    COMPLETED = "completed", "Completed"  # fully done and approved
    CANCELLED = "cancelled", "Cancelled"  # task intentionally cancelled
    ARCHIVED = "archived", "Archived"  # finalized and stored
    DRAFT = "draft", "Draft"  # task is in draft state

    @classmethod
    def get_role_status_mapping(cls):
        return {
            UserRoleChoices.OWNER: {
                "task": [
                    TaskStatusChoices.AWAITING_APPROVAL,
                    TaskStatusChoices.PENDING,
                    TaskStatusChoices.IN_PROGRESS,
                    TaskStatusChoices.PAUSED,
                    TaskStatusChoices.SUBMITTED,
                    TaskStatusChoices.REVIEW,
                    TaskStatusChoices.REVISIONS_REQUIRED,
                    TaskStatusChoices.COMPLETED,
                    TaskStatusChoices.CANCELLED,
                    TaskStatusChoices.BLOCKED,
                    TaskStatusChoices.ARCHIVED,
                ],
                "subtask": [
                    TaskStatusChoices.AWAITING_APPROVAL,
                    TaskStatusChoices.PENDING,
                    TaskStatusChoices.IN_PROGRESS,
                    TaskStatusChoices.PAUSED,
                    TaskStatusChoices.SUBMITTED,
                    TaskStatusChoices.REVIEW,
                    TaskStatusChoices.REVISIONS_REQUIRED,
                    TaskStatusChoices.COMPLETED,
                    TaskStatusChoices.CANCELLED,
                    TaskStatusChoices.BLOCKED,
                    TaskStatusChoices.ARCHIVED,
                ],
                "revision": [
                    TaskStatusChoices.AWAITING_APPROVAL,
                    TaskStatusChoices.PENDING,
                    TaskStatusChoices.IN_PROGRESS,
                    TaskStatusChoices.PAUSED,
                    TaskStatusChoices.SUBMITTED,
                    TaskStatusChoices.REVIEW,
                    TaskStatusChoices.REVISIONS_REQUIRED,
                    TaskStatusChoices.COMPLETED,
                    TaskStatusChoices.CANCELLED,
                    TaskStatusChoices.BLOCKED,
                    TaskStatusChoices.ARCHIVED,
                ],
            },
            UserRoleChoices.PROJECT_MANAGER: {
                "task": [
                    TaskStatusChoices.AWAITING_APPROVAL,
                    TaskStatusChoices.PENDING,
                    TaskStatusChoices.PAUSED,
                    TaskStatusChoices.IN_PROGRESS,
                    TaskStatusChoices.SUBMITTED,
                    TaskStatusChoices.REVIEW,
                    TaskStatusChoices.REVISIONS_REQUIRED,
                    TaskStatusChoices.COMPLETED,
                    TaskStatusChoices.CANCELLED,
                    TaskStatusChoices.BLOCKED,
                    TaskStatusChoices.ARCHIVED,
                ],
                "subtask": [
                    TaskStatusChoices.AWAITING_APPROVAL,
                    TaskStatusChoices.PENDING,
                    TaskStatusChoices.PAUSED,
                    TaskStatusChoices.IN_PROGRESS,
                    TaskStatusChoices.SUBMITTED,
                    TaskStatusChoices.REVIEW,
                    TaskStatusChoices.REVISIONS_REQUIRED,
                    TaskStatusChoices.COMPLETED,
                    TaskStatusChoices.CANCELLED,
                    TaskStatusChoices.BLOCKED,
                    TaskStatusChoices.ARCHIVED,
                ],
                "revision": [
                    TaskStatusChoices.AWAITING_APPROVAL,
                    TaskStatusChoices.PENDING,
                    TaskStatusChoices.PAUSED,
                    TaskStatusChoices.IN_PROGRESS,
                    TaskStatusChoices.SUBMITTED,
                    TaskStatusChoices.REVIEW,
                    TaskStatusChoices.REVISIONS_REQUIRED,
                    TaskStatusChoices.COMPLETED,
                    TaskStatusChoices.CANCELLED,
                    TaskStatusChoices.BLOCKED,
                    TaskStatusChoices.ARCHIVED,
                ],
            },
            UserRoleChoices.DESIGN_LEAD: {
                "task": [
                    TaskStatusChoices.PENDING,
                    TaskStatusChoices.PAUSED,
                    TaskStatusChoices.IN_PROGRESS,
                    TaskStatusChoices.SUBMITTED,
                    TaskStatusChoices.REVIEW,
                    TaskStatusChoices.COMPLETED,
                    TaskStatusChoices.CANCELLED,
                    TaskStatusChoices.ARCHIVED,
                ],
                "subtask": [
                    TaskStatusChoices.PENDING,
                    TaskStatusChoices.PAUSED,
                    TaskStatusChoices.IN_PROGRESS,
                    TaskStatusChoices.SUBMITTED,
                    TaskStatusChoices.REVIEW,
                    TaskStatusChoices.COMPLETED,
                    TaskStatusChoices.CANCELLED,
                    TaskStatusChoices.ARCHIVED,
                ],
                "revision": [
                    TaskStatusChoices.PENDING,
                    TaskStatusChoices.PAUSED,
                    TaskStatusChoices.IN_PROGRESS,
                    TaskStatusChoices.SUBMITTED,
                    TaskStatusChoices.REVIEW,
                    TaskStatusChoices.COMPLETED,
                    TaskStatusChoices.CANCELLED,
                    TaskStatusChoices.ARCHIVED,
                ],
            },
            UserRoleChoices.PRODUCTION_LEAD: {
                "task": [
                    TaskStatusChoices.PENDING,
                    TaskStatusChoices.PAUSED,
                    TaskStatusChoices.IN_PROGRESS,
                    TaskStatusChoices.SUBMITTED,
                    TaskStatusChoices.REVIEW,
                    TaskStatusChoices.COMPLETED,
                    TaskStatusChoices.CANCELLED,
                    TaskStatusChoices.ARCHIVED,
                ],
                "subtask": [
                    TaskStatusChoices.PENDING,
                    TaskStatusChoices.PAUSED,
                    TaskStatusChoices.IN_PROGRESS,
                    TaskStatusChoices.SUBMITTED,
                    TaskStatusChoices.REVIEW,
                    TaskStatusChoices.COMPLETED,
                    TaskStatusChoices.CANCELLED,
                    TaskStatusChoices.ARCHIVED,
                ],
                "revision": [
                    TaskStatusChoices.PENDING,
                    TaskStatusChoices.PAUSED,
                    TaskStatusChoices.IN_PROGRESS,
                    TaskStatusChoices.SUBMITTED,
                    TaskStatusChoices.REVIEW,
                    TaskStatusChoices.COMPLETED,
                    TaskStatusChoices.CANCELLED,
                    TaskStatusChoices.ARCHIVED,
                ],
            },
            UserRoleChoices.PHOTOGRAPHER_LEAD: {
                "task": [
                    TaskStatusChoices.PENDING,
                    TaskStatusChoices.PAUSED,
                    TaskStatusChoices.IN_PROGRESS,
                    TaskStatusChoices.SUBMITTED,
                    TaskStatusChoices.REVIEW,
                    TaskStatusChoices.COMPLETED,
                    TaskStatusChoices.CANCELLED,
                    TaskStatusChoices.ARCHIVED,
                ],
                "subtask": [
                    TaskStatusChoices.PENDING,
                    TaskStatusChoices.PAUSED,
                    TaskStatusChoices.IN_PROGRESS,
                    TaskStatusChoices.SUBMITTED,
                    TaskStatusChoices.REVIEW,
                    TaskStatusChoices.COMPLETED,
                    TaskStatusChoices.CANCELLED,
                    TaskStatusChoices.ARCHIVED,
                ],
                "revision": [
                    TaskStatusChoices.PENDING,
                    TaskStatusChoices.PAUSED,
                    TaskStatusChoices.IN_PROGRESS,
                    TaskStatusChoices.SUBMITTED,
                    TaskStatusChoices.REVIEW,
                    TaskStatusChoices.COMPLETED,
                    TaskStatusChoices.CANCELLED,
                    TaskStatusChoices.ARCHIVED,
                ],
            },
            UserRoleChoices.CLIENT: {
                "task": [
                    TaskStatusChoices.COMPLETED,
                    TaskStatusChoices.REVISIONS_REQUIRED,
                ],
                "subtask": [
                    TaskStatusChoices.COMPLETED,
                    TaskStatusChoices.REVISIONS_REQUIRED,
                ],
                "revision": [
                    TaskStatusChoices.COMPLETED,
                    TaskStatusChoices.REVISIONS_REQUIRED,
                ],
            },
            "default": {
                "task": [
                    TaskStatusChoices.PENDING,
                    TaskStatusChoices.PAUSED,
                    TaskStatusChoices.IN_PROGRESS,
                    TaskStatusChoices.SUBMITTED,
                ],
                "subtask": [
                    TaskStatusChoices.PENDING,
                    TaskStatusChoices.PAUSED,
                    TaskStatusChoices.IN_PROGRESS,
                    TaskStatusChoices.SUBMITTED,
                ],
                "revision": [],
            },
        }


class ProductionStageChoices(models.TextChoices):
    """
    Production pipeline stages for tasks linked to a Purchase Order.
    Separate from TaskStatusChoices — only set on production tasks.
    Jana advances these; Bravo prompts but never auto-advances.
    """

    NOT_STARTED = "not_started", "Not Started"
    OUT_FOR_VENDOR_QUOTE = "out_for_vendor_quote", "Out for Vendor Quote"
    IN_DESIGN = "in_design", "In Design"
    AWAITING_CLIENT_REVIEW = "awaiting_client_review", "Awaiting Client Review"
    IN_PRODUCTION = "in_production", "In Progress Production"
    COMPLETE_IN_HANDS = "complete_in_hands", "Complete / In Hands"
    READY_TO_BILL = "ready_to_bill", "Ready to Bill"
    BILLED = "billed", "Billed"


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
    DRAFT = "draft", "Draft"
    IN_PROGRESS = "in_progress", "In Progress"
    READY = "ready", "Ready to Send"
    SENT = "sent", "Sent to Client"
    REVISION_REQUESTED = "revision_requested", "Revision Requested by Client"
    REVISED = "revised", "Revised Internally"
    RE_SENT = "re_sent", "Re-sent to Client"
    WON = "won", "Won"
    LOST = "lost", "Lost"
    ARCHIVED = "archived", "Archived"
    PENDING = "pending", "Pending Client Review"
    APPROVED = "approved", "Approved by Client"
    REJECTED = "rejected", "Rejected by Client"
    REVIEW = "review", "Review Requested by Client"


class OpportunityTypeChoices(models.TextChoices):
    MERCHANDISE = "merchandise", "Merchandise"
    RESTOCK = "restock", "Restock"
    PRODUCTION = "production", "Production"
    DESIGN = "design", "Design"
    PRINT = "print", "Print"
    BRANDING = "branding", "Branding"
    WEBSITE = "website", "Website"
    PHOTOGRAPHY = "photography", "Photography"
    OTHER = "other", "Other"


class UrgencyChoices(models.TextChoices):
    LOW = "low", "Low"
    NORMAL = "normal", "Normal"
    HIGH = "high", "High"
    URGENT = "urgent", "Urgent"


class OpportunityStatusChoices(models.TextChoices):
    NEW = "new", "New"
    QUALIFIED = "qualified", "Qualified"
    PROPOSAL_REQUESTED = "proposal_requested", "Proposal Requested"
    CONVERTED = "converted", "Converted"
    LOST = "lost", "Lost"
    ARCHIVED = "archived", "Archived"


class ProposalVersionStatusChoices(models.TextChoices):
    DRAFT = "draft", "Draft"
    SENT = "sent", "Sent to Client"
    APPROVED = "approved", "Approved by Client"
    REJECTED = "rejected", "Rejected by Client"
    SUPERSEDED = "superseded", "Superseded by New Version"


class TaskRecurrenceFrequencyChoices(models.TextChoices):
    DAILY = "daily", "Daily"
    WEEKDAYS = "weekdays", "Weekdays (Mon-Fri)"
    WEEKLY = "weekly", "Weekly"
    BIWEEKLY = "biweekly", "Bi-Weekly"
    MONTHLY = "monthly", "Monthly"
    CUSTOM = "custom", "Custom"


class TaskRecurrenceUnitChoices(models.TextChoices):
    """Unit for custom recurrence intervals (e.g. every 3 `weeks`)."""

    DAYS = "days", "Days"
    WEEKS = "weeks", "Weeks"
    MONTHS = "months", "Months"


class TaskRecurrenceStatusChoices(models.TextChoices):
    ACTIVE = "active", "Active"
    PAUSED = "paused", "Paused"
    STOPPED = "stopped", "Stopped"
    # reached its end date; no more instances will be created
    COMPLETED = "completed", "Completed"


class TaskTypeChoices(models.TextChoices):
    """
    Routing category for a task. Drives automatic assignee selection via route_task().
    Null on existing tasks — routing only fires when task_type is explicitly set.
    """
    PRODUCTION   = "production",   "Production"
    PHOTOGRAPHY  = "photography",  "Photography"
    VIDEO_EDIT   = "video_edit",   "Video Edit"
    WAREHOUSE    = "warehouse",    "Warehouse"
    DESIGN       = "design",       "Design"
    SOCIAL_POST  = "social_post",  "Social Post"
    SYSTEM       = "system",       "System"


class TaskComplexityChoices(models.TextChoices):
    SIMPLE  = "simple",  "Simple"
    MEDIUM  = "medium",  "Medium"
    COMPLEX = "complex", "Complex"


class TaskPlanFeedbackActionChoices(models.TextChoices):
    APPROVED = "approved", "Approved"  # PM accepted AI suggestion as-is
    EDITED = "edited", "Edited"  # PM changed hours, assignee, or order
    SKIPPED = "skipped", "Skipped"  # PM removed this task from the plan
    REJECTED = "rejected", "Rejected"  # PM disagreed with the task entirely
    REORDERED = "reordered", "Reordered"  # PM only changed the sequence
