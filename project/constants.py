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


class ProjectWorkTypeChoices(models.TextChoices):
    # Design
    DESIGN_LOGO = "design_logo", "Logo Design"
    DESIGN_PRINT = "design_print", "Print Design"
    DESIGN_SOCIAL = "design_social", "Social Graphics"
    DESIGN_WEBASSET = "design_webasset", "Web Assets"

    # Merchandise
    MERCH_APPAREL = "merch_apparel", "Apparel"
    MERCH_SIGNAGE = "merch_signage", "Signage"
    MERCH_SWAG = "merch_swag", "Promotional Items"
    MERCH_PACKAGING = "merch_packaging", "Packaging"

    # Digital
    DIGITAL_WEBSITE = "digital_website", "Website"
    DIGITAL_EMAIL = "digital_email", "Email Template"
    DIGITAL_PRESENTATION = "digital_presentation", "Presentation"

    @classmethod
    def get_merchandise_order_choices(cls):
        return [
            choice
            for choice in ProjectWorkTypeChoices
            if choice.name.startswith("MERCH")
        ]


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


class ProjectDeliveryMethodChoices(models.TextChoices):
    PICKUP = "pickup", "Pickup"
    COURIER = "courier", "Courier"


class DecorationMethodChoices(models.TextChoices):
    SCREEN_PRINT = "screen_print", "Screen Print"
    EMBROIDERY = "embroidery", "Embroidery"
    DTF = "dtf", "Direct to Film"
    HEAT_PRESS = "heat_press", "Heat Press"
    LASER_ENGRAVING = "laser_engraving", "Laser Engraving"
    FABRIC_DECORATION = "fabric_decoration", "Fabric Decoration"
    SUBLIMATION = "sublimation", "Sublimation"
    OTHER = "other", "Other"


class TaskAssetEntryTypeChoices(models.TextChoices):
    """
    The type of file for this task. It can be either a file submitted by the assignee and a file that is part of the task itself.
    """

    TASK = "task", "Task File"
    SUBMISSION = "submission", "Submission"
