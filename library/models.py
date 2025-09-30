from typing import Any, Iterable, MutableMapping
from django.contrib.postgres.fields import ArrayField
from django.db import models
from django.dispatch import receiver

from app.utils.mixins.models import ModelManager
from library.ai import analyze_asset
from library.constants import AssetTypeChoices, FileTypeChoices
from user.models import ModelMixin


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
    project = models.ForeignKey(
        "project.Project",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="assets",
    )
    file = models.FileField(upload_to="assets/")
    tags = ArrayField(models.CharField(max_length=255), blank=True, null=True)
    file_type = models.CharField(
        max_length=100, choices=FileTypeChoices.choices, default="", blank=True
    )
    asset_type = models.CharField(
        max_length=100, choices=AssetTypeChoices.choices, default="", blank=True
    )


class DesignAsset(Asset):
    objects = DesignAssetManager()

    class Meta:
        proxy = True

    def save(self, *args, **kwargs) -> None:
        if not self.asset_type:
            self.asset_type = AssetTypeChoices.DESIGN
        return super().save(*args, **kwargs)


@receiver(signal=models.signals.pre_save, sender=DesignAsset)
def embed_asset(instance, *args, **kwargs):
    emb = analyze_asset(instance)
    instance.tags = emb.tags
    instance.file_type = emb.file_type
