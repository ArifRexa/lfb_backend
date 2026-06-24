"""
Toast Daily Sales Summary models.

Models for processing Toast POS sales summary emails and creating demand signals.
Follows the C4 specification with proper ForeignKey relationships.
"""

from datetime import date, timedelta
from django.db import models
from app.utils.mixins.models import ModelMixin


class ToastSalesEmail(ModelMixin):
    """
    Tracking record for Toast Daily Sales Summary emails.

    Links to a GmailEmail and tracks processing status.
    Similar to BillingEmail pattern.
    """

    class ProcessingStatus(models.TextChoices):
        PENDING = "pending", "Pending"
        PROCESSING = "processing", "Processing"
        COMPLETED = "completed", "Completed"
        FAILED = "failed", "Failed"
        NO_MATCH = "no_match", "No Match"
        SKIPPED = "skipped", "Skipped"

    gmail_email = models.OneToOneField(
        "GmailEmail",
        on_delete=models.CASCADE,
        related_name="toast_sales_record",
    )
    store = models.ForeignKey(
        "inventory.Location",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="toast_sales_emails",
        help_text="Store/location from email",
    )
    sales_date = models.DateField(
        null=True,
        blank=True,
        help_text="Sales date or date range from email",
    )
    processing_status = models.CharField(
        max_length=20,
        choices=ProcessingStatus.choices,
        default=ProcessingStatus.PENDING,
    )
    confidence = models.FloatField(
        default=0.0,
        help_text="Parsing confidence score (0.0-1.0)",
    )
    total_items = models.PositiveIntegerField(
        default=0,
        help_text="Total line items parsed",
    )
    mapped_items = models.PositiveIntegerField(
        default=0,
        help_text="Items successfully mapped to products",
    )
    unmapped_items = models.JSONField(
        default=list,
        blank=True,
        help_text="List of unmapped item details",
    )
    raw_payload = models.JSONField(
        default=dict,
        blank=True,
        help_text="Raw parsed data from CSV",
    )
    idempotency_hash = models.CharField(
        max_length=64,
        unique=True,
        db_index=True,
        help_text="Hash to prevent duplicate processing",
    )
    demands_created = models.PositiveIntegerField(
        default=0,
        help_text="Number of DemandSignal records created",
    )
    requires_review = models.BooleanField(
        default=False,
        db_index=True,
    )
    processing_result = models.JSONField(
        default=dict,
        blank=True,
        help_text="Result details from processing",
    )

    class Meta:
        db_table = "integration_toast_sales_emails"
        verbose_name = "Toast Sales Email"
        verbose_name_plural = "Toast Sales Emails"
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["processing_status"]),
            models.Index(fields=["store", "-created_at"]),
            models.Index(fields=["requires_review"]),
        ]

    def __str__(self):
        store_name = self.store.name if self.store else "Unknown"
        return f"ToastSales: {store_name} ({self.processing_status})"

    def mark_processing(self):
        """Mark as processing."""
        self.processing_status = self.ProcessingStatus.PROCESSING
        self.save(update_fields=["processing_status", "updated_at"])

    def mark_completed(self, result: dict = None):
        """Mark as completed."""
        self.processing_status = self.ProcessingStatus.COMPLETED
        if result:
            self.processing_result = result
        self.save(update_fields=["processing_status", "processing_result", "updated_at"])

    def mark_failed(self, error: str):
        """Mark as failed."""
        self.processing_status = self.ProcessingStatus.FAILED
        self.processing_result = {"error": error}
        self.save(update_fields=["processing_status", "processing_result", "updated_at"])

    def mark_skipped(self, reason: str):
        """Mark as skipped."""
        self.processing_status = self.ProcessingStatus.SKIPPED
        self.processing_result = {"reason": reason}
        self.save(update_fields=["processing_status", "processing_result", "updated_at"])


class ToastItemMapping(ModelMixin):
    """
    Mapping between Toast item names and internal Products (SKUs).

    Supports both store-specific and global mappings.
    Uses ForeignKey to inventory.Product instead of CharField for SKU.
    """

    class MappingType(models.TextChoices):
        EXACT = "exact", "Exact Match"
        FUZZY = "fuzzy", "Fuzzy Match"

    toast_item_name = models.CharField(
        max_length=512,
        db_index=True,
        help_text="Original item name from Toast sales data",
    )
    product = models.ForeignKey(
        "inventory.Product",
        on_delete=models.CASCADE,
        related_name="toast_item_mappings",
        help_text="Mapped product (uses product.sku)",
    )
    store = models.ForeignKey(
        "inventory.Location",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="toast_item_mappings",
        help_text="Store for store-specific mapping (NULL for global)",
    )
    mapping_type = models.CharField(
        max_length=20,
        choices=MappingType.choices,
        default=MappingType.EXACT,
    )
    confidence_score = models.FloatField(
        default=1.0,
        help_text="Confidence score of the mapping",
    )
    is_active = models.BooleanField(
        default=True,
        db_index=True,
    )
    notes = models.TextField(
        blank=True,
        help_text="Additional notes",
    )

    class Meta:
        db_table = "integration_toast_item_mappings"
        verbose_name = "Toast Item Mapping"
        verbose_name_plural = "Toast Item Mappings"
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["toast_item_name", "store", "is_active"]),
            models.Index(fields=["product", "is_active"]),
        ]

    def __str__(self):
        store_name = self.store.name if self.store else "Global"
        sku = self.product.sku if self.product else "No SKU"
        return f"{self.toast_item_name} -> {sku} ({store_name})"


class DemandSignal(ModelMixin):
    """
    Demand signal from Toast sales data.

    Tracks quantity sold for Product/Location combinations.
    Used for replenishment planning.
    """

    class SourceType(models.TextChoices):
        TOAST = "toast", "Toast POS"
        MANUAL = "manual", "Manual Entry"

    product = models.ForeignKey(
        "inventory.Product",
        on_delete=models.CASCADE,
        related_name="demand_signals",
        help_text="Product (SKU) for this demand",
    )
    location = models.ForeignKey(
        "inventory.Location",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="demand_signals",
    )
    client = models.ForeignKey(
        "user.ClientUser",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="demand_signals",
    )
    quantity_sold = models.PositiveIntegerField(
        help_text="Number of units sold",
    )
    revenue = models.DecimalField(
        max_digits=16,
        decimal_places=2,
        null=True,
        blank=True,
    )
    sales_date = models.DateField(
        db_index=True,
    )
    source = models.CharField(
        max_length=20,
        choices=SourceType.choices,
        default=SourceType.TOAST,
    )
    source_email = models.ForeignKey(
        ToastSalesEmail,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="demand_signals",
    )
    raw_payload = models.JSONField(
        default=dict,
        blank=True,
    )
    idempotency_hash = models.CharField(
        max_length=64,
        unique=True,
        db_index=True,
    )
    confidence = models.FloatField(
        default=1.0,
    )

    class Meta:
        db_table = "integration_demand_signals"
        verbose_name = "Demand Signal"
        verbose_name_plural = "Demand Signals"
        ordering = ["-sales_date", "-created_at"]
        indexes = [
            models.Index(fields=["product", "-sales_date"]),
            models.Index(fields=["client", "-sales_date"]),
            models.Index(fields=["location", "-sales_date"]),
            models.Index(fields=["idempotency_hash"]),
        ]

    def __str__(self):
        sku = self.product.sku if self.product else "No SKU"
        return f"{sku} x{self.quantity_sold} on {self.sales_date}"

    @property
    def week_starting(self) -> date:
        """
        Calculate the Monday of the week for this sales date.

        Required by C5/C16 for weekly demand aggregation.
        """
        if not self.sales_date:
            return date.today()
        weekday = self.sales_date.weekday()
        days_since_monday = weekday
        monday = self.sales_date - timedelta(days=days_since_monday)
        return monday