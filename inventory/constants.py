from django.db import models
from django.db.models import Case, CharField, F, Func, IntegerField, Value, When
from django.db.models.functions import Trim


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


SHIRT_SIZE_RANKS = [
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

_SIZE_SUFFIX_SEPARATORS = (" - ", " ", "-")
_SIZE_STRIP_PATTERN = (
    r"[\s\-]+(?:5XL|4XL|3XL|XXXL|2XL|XXL|XXS|XL|XS|L|M|S)\s*$"
)


class _RegexpReplace(Func):
    function = "REGEXP_REPLACE"
    output_field = CharField()


def shirt_size_order_whens(field_name: str, *, match_suffix: bool = False):
    whens = []
    if match_suffix:
        suffix_ranks = sorted(
            SHIRT_SIZE_RANKS, key=lambda r: -max(len(s) for s in r[1])
        )
        for rank, sizes in suffix_ranks:
            for size in sorted(sizes, key=len, reverse=True):
                for sep in _SIZE_SUFFIX_SEPARATORS:
                    whens.append(
                        When(
                            **{f"{field_name}__iendswith": f"{sep}{size}"},
                            then=Value(rank),
                        )
                    )
    for rank, sizes in SHIRT_SIZE_RANKS:
        for size in sizes:
            whens.append(
                When(**{f"{field_name}__iexact": size}, then=Value(rank))
            )
    return whens


def shirt_size_order_case(field_name: str = "name", *, match_suffix: bool = False):
    return Case(
        *shirt_size_order_whens(field_name, match_suffix=match_suffix),
        default=Value(100),
        output_field=IntegerField(),
    )


def shirt_size_stripped_name(field_name: str = "name"):
    return Trim(
        _RegexpReplace(
            F(field_name),
            Value(_SIZE_STRIP_PATTERN),
            Value(""),
            Value("i"),
        )
    )
