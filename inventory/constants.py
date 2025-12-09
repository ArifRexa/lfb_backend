from django.db import models


class MovementTypeChoices(models.TextChoices):
    SHIPMENT = "shipment", "Shipment"
    PICKUP = "pickup", "Pickup"
    RECEIVING = "receiving", "Receiving"
    MANUAL_ENTRY = "manual_entry", "Manual Entry"
    ADJUSTMENT = "adjustment", "Adjustment"


class SourceChoices(models.TextChoices):
    SHOPIFY = "shopify", "Shopify"
    EMAIL = "email", "Email"
    FORM = "form", "Form"
    SYSTEM = "system", "System"
    OTHER = "other", "Other"
    MANUAL = "manual", "Manual"
