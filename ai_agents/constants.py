from django.db import models


class ActionTypeChoices(models.TextChoices):
    """
    Throttle / Fireflies action-item classification.

    Used by ActionItemBadge.action_type and Fireflies context extraction.
    """

    APPROVAL = "approval", "Approval"
    REJECTION = "rejection", "Rejection"
    STATUS_CHANGE = "status_change", "Status Change"
    TASK_CREATION = "task_creation", "Task Creation"
    SCOPE_CHANGE = "scope_change", "Scope Change"
    REVISION_REQUEST = "revision_request", "Revision Request"
    FOLLOW_UP = "follow_up", "Follow Up"
    INFORMATION = "information", "Information"
    BUDGET_SIGNAL = "budget_signal", "Budget Signal"
    TIMELINE_SIGNAL = "timeline_signal", "Timeline Signal"
    PERSONNEL_CHANGE = "personnel_change", "Personnel Change"
    VENDOR_CONFIRMATION = "vendor_confirmation", "Vendor Confirmation"
