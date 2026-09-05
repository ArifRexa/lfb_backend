from django.db import models
from django.db.models import Case, IntegerField, Value, When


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


class ReservationKindChoices(models.TextChoices):
    RESERVED = "reserved", "Reserved (outgoing hold)"
    INCOMING = "incoming", "Incoming (expected from PO)"


class ReservationStatusChoices(models.TextChoices):
    ACTIVE = "active", "Active"
    RELEASED = "released", "Released"
    FULFILLED = "fulfilled", "Fulfilled"


def shirt_size_order_case(field_name: str = "name"):
    size_ranks = [
        (0, ("XXS",)),
        (1, ("XS",)),
        (2, ("S",)),
        (3, ("M",)),
        (4, ("L",)),
        (5, ("XL",)),
        (6, ("2XL", "XXL")),
        (7, ("3XL", "XXXL")),
        (8, ("4XL",)),
        (9, ("5XL",)),
    ]
    whens = [
        When(**{f"{field_name}__iexact": size}, then=Value(rank))
        for rank, sizes in size_ranks
        for size in sizes
    ]
    return Case(*whens, default=Value(100), output_field=IntegerField())
