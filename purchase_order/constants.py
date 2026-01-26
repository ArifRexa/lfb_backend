from django.db.models import TextChoices


class VendorTypeChoices(TextChoices):
    SERVICE = "service", "Service"
    PRODUCT = "product", "Product"
    OTHER = 'other", "Other"'
