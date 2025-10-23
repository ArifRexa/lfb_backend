from django.db import models


class ProjectComplexityChoices(models.TextChoices):
    SIMPLE = "simple", "Simple"
    MEDIUM = "medium", "Medium"
    COMPLEX = "complex", "Complex"


class ProjectStatusChoices(models.TextChoices):
    PENDING = "pending", "Pending"
    APPROVED_BY_OWNER = "owner_approved", "Approved by Owner"
    IN_PROGRESS = "in_progress", "In Progress"
    REVIEW = "review", "Review"
    REVISION = "revision", "Revision"
    APPROVED = "approved", "Approved"
    COMPLETED = "completed", "Completed"
    CANCELLED = "cancelled", "Cancelled"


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
    AWAITING_APPROVAL = (
        "awaiting_approval",
        "Awaiting Approval",
    )  # awaiting approval from PM
    PENDING = "pending", "Pending"
    IN_PROGRESS = "in_progress", "In Progress"
    PAUSED = "paused", "Paused"
    COMPLETED = "completed", "Completed"
    CANCELLED = "cancelled", "Cancelled"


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