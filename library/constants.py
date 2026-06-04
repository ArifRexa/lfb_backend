from django.db.models import TextChoices


class FileTypeChoices(TextChoices):
    IMAGE = "image", "Image"
    DOCUMENT = "document", "Document"
    ARCHIVE = "archive", "Archive"
    FONT = "font", "Font"
    OTHER = "other", "Other"


class AssetTypeChoices(TextChoices):
    DESIGN = "design", "Design"
    PROJECT_REQUIREMENT = "project_requirement", "Project Requirement"
    LEARNING = "learning", "Learning"
    TASK_ATTACHMENT = "task_attachment", "Task Attachment"
    PURCHASE_ORDER_INVOICE = "purchase_order_invoice", "Purchase Order Invoice"
    BILL_INVOICE = "bill_invoice", "Bill/Invoice"
    EMAIL_ATTACHMENT = "email_attachment", "Email Attachment"
    SOCIAL_CONCEPT = "social_concept", "Social Concept"
    OTHER = "other", "Other"
