from django.db.models import TextChoices

class ActivityType(TextChoices):
    QUOTE_CREATED = "quote_created", "Quote Created"
    QUOTE_APPROVED = "quote_approved", "Quote Approved"

    INVOICE_CREATED = "invoice_created", "Invoice Created"
    INVOICE_GENERATED = "invoice_generated", "Invoice Generated"
    INVOICE_PAID = "invoice_paid", "Invoice Paid"

    ORDER_PLACED = "order_placed", "Order Placed"
    ORDER_UPDATED = "order_updated", "Order Updated"

    PROPOSAL_SENT = "proposal_sent", "Proposal Sent"
    PROPOSAL_REJECTED = "proposal_rejected", "Proposal Rejected"
    PROPOSAL_APPROVED = "proposal_approved", "Proposal Approved"

    TASK_CREATED = "task_created", "Task Created"
    TASK_COMPLETED = "task_completed", "Task Completed"

    FILE_UPLOADED = "file_uploaded", "File Uploaded"

    PRODUCTION_STARTED = "production_started", "Production Started"
    PRODUCTION_COMPLETED = "production_completed", "Production Completed"

    PROJECT_CREATED = "project_created", "Project Created"
    PROJECT_STATUS_CHANGED = "project_status_changed", "Project Status Changed"
    PROJECT_COMPLETED = "project_completed", "Project Completed"
    PROJECT_CANCELLED = "project_cancelled", "Project Cancelled"
    PROJECT_ARCHIVED = "project_archived", "Project Archived"
    PROJECT_UNARCHIVED = "project_unarchived", "Project Unarchived"
    PROJECT_RESTORED = "project_restored", "Project Restored"

