from django.db import models

from app.utils.mixins.models import ModelMixin


class Location(ModelMixin):
    name = models.CharField(
        max_length=255,
        unique=True,
        help_text="Name of the physical location (e.g., Warehouse A, Shelf B2)",
    )
    ordering = models.PositiveIntegerField(
        default=0,
        help_text="Ordering index for displaying locations in a specific order",
        blank=True,
    )
    length = models.DecimalField(
        max_digits=8,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Usable length of the location in inches",
    )
    width = models.DecimalField(
        max_digits=8,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Usable width of the location in inches",
    )
    height = models.DecimalField(
        max_digits=8,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Usable height of the location in inches",
    )
    max_weight = models.DecimalField(
        max_digits=10,
        decimal_places=3,
        null=True,
        blank=True,
        help_text="Maximum weight capacity of the location in pounds (lbs)",
    )

    @property
    def has_dimensions(self) -> bool:
        return all(
            value is not None and value > 0
            for value in (self.length, self.width, self.height)
        )

    @property
    def capacity_volume(self) -> float | None:
        """Usable volume in cubic inches, or None when dimensions are unknown."""
        if not self.has_dimensions:
            return None
        return float(self.length) * float(self.width) * float(self.height)

    @classmethod
    def get_default_location(cls) -> "Location":
        location, _ = cls.objects.get_or_create(
            name="Unassigned", defaults={"ordering": 1}
        )
        return location

    def save(self, *args, **kwargs) -> None:
        if not self.pk:
            last_ordering = (
                Location.objects.aggregate(max_ordering=models.Max("ordering"))[
                    "max_ordering"
                ]
                or 0
            )
            if self.ordering == 0:
                self.ordering = last_ordering + 1
        return super().save(*args, **kwargs)

    class Meta:
        ordering = ["ordering", "name"]


class ShopifyLocation(ModelMixin):
    company = models.ForeignKey(
        "client.Company",
        on_delete=models.CASCADE,
        related_name="shopify_locations",
    )
    shopify_location_id = models.CharField(
        max_length=255,
        unique=True,
        help_text="Shopify location ID",
    )
    name = models.CharField(
        max_length=255,
        help_text="Name of the Shopify location",
    )
    last_sync_at = models.DateTimeField(
        help_text="Last sync time of the Shopify location",
    )
