from django.db.models import TextChoices


class BillStatusChoices(TextChoices):
    DRAFT = "draft", "Draft"
    APPROVED = "approved", "Approved"
    SENT = "sent", "Sent"
    PAID = "paid", "Paid"
    CANCELLED = "cancelled", "Cancelled"
    # OVERDUE = "overdue", "Overdue"
    DEPOSITED = "deposited", "Deposited"


class TaxTypeChoices(TextChoices):
    PERCENTAGE = "percentage", "Percentage"
    AMOUNT = "amount", "Amount"


class DiscountTypeChoices(TextChoices):
    PERCENTAGE = "percentage", "Percentage"
    AMOUNT = "amount", "Amount"


class BillSourceChoices(TextChoices):
    MANUAL = "manual", "Manual"
    EMAIL = "email", "Email (Auto-generated)"


class PayableBillStatusChoices(TextChoices):
    PENDING = "pending", "Pending"
    PAID = "paid", "Paid"
    APPROVED = "approved", "Approved"
