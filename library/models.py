from django.contrib.postgres.fields import ArrayField
from django.db import models
from django.dispatch import receiver

from library.ai import analyze_asset
from library.constants import AssetTypeChoices
from user.models import ModelMixin


class DesignAsset(ModelMixin):
    project = models.ForeignKey(
        "project.Project",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="design_assets",
    )
    file = models.FileField(upload_to="design_assets/")
    tags = ArrayField(models.CharField(max_length=255), blank=True, null=True)
    file_type = models.CharField(
        max_length=100, choices=AssetTypeChoices.choices, default="", blank=True
    )


@receiver(signal=models.signals.pre_save, sender=DesignAsset)
def embed_asset(instance, *args, **kwargs):
    emb = analyze_asset(instance)
    instance.tags = emb.tags
    instance.file_type = emb.file_type
