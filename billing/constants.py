from django.db.models import TextChoices


class BillStatusChoices(TextChoices):
    DRAFT = "draft", "Draft"
    APPROVED = "approved", "Approved"
    SENT = "sent", "Sent"
    PAID = "paid", "Paid"
    CANCELLED = "cancelled", "Cancelled"
    OVERDUE = "overdue", "Overdue"


class TaxTypeChoices(TextChoices):
    PERCENTAGE = "percentage", "Percentage"
    AMOUNT = "amount", "Amount"
