from django.db import models


class MovementTypeChoices(models.TextChoices):
    ADJUSTMENT = "adjustment", "Adjustment"
    SHIPMENT_IN = "shipment_in", "Received Shipment"
    SHIPMENT_OUT = "shipment_out", "Sent Shipment"


class SourceChoices(models.TextChoices):
    SHOPIFY = "shopify", "Shopify"
    EMAIL = "email", "Email"
    FORM = "form", "Form"
    SYSTEM = "system", "System"
    OTHER = "other", "Other"
    MANUAL = "manual", "Manual"

class VariantTypeChoices(models.TextChoices):
    FINISHED = "finished", "Finished"
