from typing import Any, Iterable, MutableMapping
from django.contrib.postgres.fields import ArrayField
from django.db import models
from django.dispatch import receiver

from app.utils.mixins.models import ModelManager
from library.constants import AssetTypeChoices, FileTypeChoices
from user.models import ModelMixin
from django.contrib.contenttypes.models import ContentType
from django.contrib.contenttypes.fields import GenericForeignKey


def asset_upload_path(instance: "Asset", filename: str) -> str:
    """
    Store assets under organized folders based on content type.

    Folder structure:
    - Projects: assets/projects/{client_name}/{project_name}/
    - Bills: assets/bills/{client_name}/{bill_code}/
    - Purchase Orders: assets/purchase_orders/{vendor_name}/PO-{po_code}/
    - Default: assets/
    """
    obj = getattr(instance, "content_object", None)
    model_name = getattr(getattr(obj, "_meta", None), "model_name", "") if obj else ""

    if not model_name and getattr(instance, "content_type", None):
        model_name = instance.content_type.model

    # Handle Project assets
    if model_name == "project":
        client_name = getattr(getattr(obj, "client", None), "name", "") or "client"
        project_name = getattr(obj, "name", "") or "project"
        return f"assets/projects/{client_name}/{project_name}/{filename}"

    # Handle Bill assets
    elif model_name == "bill":
        client_name = getattr(getattr(obj, "client", None), "name", "") or "client"
        bill_code = getattr(obj, "code", "") or "bill"
        return f"assets/bills/{client_name}/{bill_code}/{filename}"

    # Handle Purchase Order assets
    elif model_name == "order":
        # Check if it's purchase_order.Order
        app_label = getattr(getattr(obj, "_meta", None), "app_label", "")
        if app_label == "purchase_order":
            vendor_name = getattr(getattr(obj, "vendor", None), "name", "") or "vendor"
            po_code = getattr(obj, "code", "") or "po"
            return f"assets/purchase_orders/{vendor_name}/PO-{po_code}/{filename}"

    # Default path
    return f"assets/{filename}"


class DesignAssetManager(ModelManager):
    def get_queryset(self):
        return super().get_queryset().filter(asset_type=AssetTypeChoices.DESIGN)

    def get_or_create(
        self, defaults: MutableMapping[str, Any] | None = ..., **kwargs: Any
    ) -> tuple[Any, bool]:
        return super().get_or_create(
            defaults, asset_type=AssetTypeChoices.DESIGN, **kwargs
        )


class Asset(ModelMixin):
    # project = models.ForeignKey(
    #     "project.Project",
    #     on_delete=models.CASCADE,
    #     null=True,
    #     blank=True,
    #     related_name="assets",
    # )
    file = models.FileField(upload_to=asset_upload_path)
    tags = ArrayField(
        models.CharField(max_length=255, blank=True), blank=True, null=True
    )
    file_type = models.CharField(
        max_length=100, choices=FileTypeChoices.choices, default="", blank=True
    )
    asset_type = models.CharField(
        max_length=100, choices=AssetTypeChoices.choices, default="", blank=True
    )

    content_type = models.ForeignKey(
        ContentType, on_delete=models.SET_NULL, null=True, blank=True
    )
    object_id = models.PositiveIntegerField(null=True, blank=True)

    details = models.TextField(default="", blank=True)

    content_object = GenericForeignKey("content_type", "object_id")

    class Meta:
        indexes = [
            models.Index(fields=["content_type", "object_id"]),
        ]
        verbose_name_plural = "Assets"


class DesignAsset(Asset):
    objects = DesignAssetManager()

    class Meta:
        proxy = True

    def save(self, *args, **kwargs) -> None:
        if not self.asset_type:
            self.asset_type = AssetTypeChoices.DESIGN
        return super().save(*args, **kwargs)


@receiver(signal=models.signals.post_save, sender=Asset)
@receiver(signal=models.signals.post_save, sender=DesignAsset)
def add_to_search_index(sender, instance, created, *args, **kwargs):
    """
    Trigger async analysis and indexing on asset save.

    Uses Celery for async processing to avoid blocking the request.
    """
    # Import here to avoid circular imports
    from library.tasks import analyze_asset_async

    # Queue async analysis task
    analyze_asset_async.delay(instance.id)
