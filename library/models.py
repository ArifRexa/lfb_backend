from typing import Any, Iterable, MutableMapping
from django.contrib.postgres.fields import ArrayField
from django.db import models
from django.dispatch import receiver

from app.utils.mixins.models import ModelManager
from library.constants import AssetTypeChoices, FileTypeChoices
from library.utils import (
    build_hierarchical_path,
    get_client_from_object,
    get_project_from_object,
    get_vendor_from_object,
)
from user.models import ModelMixin
from django.contrib.contenttypes.models import ContentType
from django.contrib.contenttypes.fields import GenericForeignKey


def asset_upload_path(instance: "Asset", filename: str) -> str:
    """
    Store assets under organized folders based on content type with hierarchical structure.

    Folder structure:
    - Projects: assets/projects/{client_name}/{project_code}/
    - Bills (with client & project): assets/bills/{client_name}/{project_code}/{bill_code}/
    - Bills (with client only): assets/bills/{client_name}/{bill_code}/
    - Bills (no client): assets/bills/{bill_code}/
    - Purchase Orders (with client & project): assets/purchase_orders/{client_name}/{project_code}/PO-{po_code}/
    - Purchase Orders (with client only): assets/purchase_orders/{client_name}/PO-{po_code}/
    - Purchase Orders (no client): assets/purchase_orders/{vendor_name}/PO-{po_code}/
    - Default: assets/
    """
    obj = getattr(instance, "content_object", None)
    model_name = getattr(getattr(obj, "_meta", None), "model_name", "") if obj else ""

    if not model_name and getattr(instance, "content_type", None):
        model_name = instance.content_type.model

    # Handle Project assets
    if model_name == "project":
        client = get_client_from_object(obj)
        project_code = getattr(obj, "code", "") or "project"
        return build_hierarchical_path(
            base_folder="projects",
            client=client,
            entity_code=project_code,
            filename=filename
        )

    # Handle Bill assets
    elif model_name == "bill":
        client = get_client_from_object(obj)
        project = get_project_from_object(obj)
        bill_code = getattr(obj, "code", "") or "bill"
        return build_hierarchical_path(
            base_folder="bills",
            client=client,
            project=project,
            entity_code=bill_code,
            filename=filename
        )

    # Handle Purchase Order assets
    elif model_name == "order":
        # Check if it's purchase_order.Order
        app_label = getattr(getattr(obj, "_meta", None), "app_label", "")
        if app_label == "purchase_order":
            client = get_client_from_object(obj)
            project = get_project_from_object(obj)
            vendor = get_vendor_from_object(obj)
            po_code = f"PO-{getattr(obj, 'code', '') or 'po'}"
            return build_hierarchical_path(
                base_folder="purchase_orders",
                client=client,
                project=project,
                entity_code=po_code,
                vendor=vendor,
                filename=filename
            )

    # Email attachments — organized by year/month with UUID prefix to avoid collisions
    if getattr(instance, "asset_type", None) == "email_attachment":
        import uuid
        from django.utils import timezone as tz
        now = tz.now()
        return f"assets/emails/{now.year}/{now.month:02d}/{uuid.uuid4().hex[:8]}/{filename}"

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

    # File-format governance (Client Portal Phase 3, spec §3.5).
    # Source formats require a brand-identity contract; rendered formats
    # are fine for any client. The check runs on the file extension —
    # resilient to whatever upstream MIME sniffing decides `file_type`
    # should be (that field is a coarse category, not a format).
    _SOURCE_EXTENSIONS = {
        ".ai", ".eps", ".psd", ".indd", ".sketch", ".fig", ".xd", ".afdesign",
    }
    _RENDERED_EXTENSIONS = {
        ".jpg", ".jpeg", ".png", ".pdf", ".gif", ".webp", ".svg", ".tiff", ".tif",
    }

    def is_source_file(self) -> bool:
        """True if the file extension is a designer source format."""
        path = getattr(self.file, "name", "") or ""
        import os

        _, ext = os.path.splitext(path)
        return ext.lower() in self._SOURCE_EXTENSIONS

    def can_be_seen_by(self, user) -> bool:
        """Contract-type-aware access check.

        Staff (non-CLIENT) users always pass. CLIENT users pass on
        rendered files. Source files only pass when the caller's tenant
        holds a brand-identity contract.

        A missing or unrecognized extension defaults to rendered — we'd
        rather accidentally show a PDF than accidentally leak a PSD.
        """
        from user.constants import UserRoleChoices

        if user is None:
            return False
        if getattr(user, "role", None) != UserRoleChoices.CLIENT:
            return True

        # Rendered files: always allowed for the tenant owner.
        if not self.is_source_file():
            return True

        # Source files require brand_identity contract on the caller's tenant.
        try:
            from ai_agents.services.client_permissions import tenant_profile_for

            profile = tenant_profile_for(user)
            if profile is None:
                return False
            return "brand_identity" in (profile.contract_types or [])
        except Exception:
            return False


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
