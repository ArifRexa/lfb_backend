from django.contrib.postgres.fields import ArrayField
from django.db import models

from app.utils.mixins.models import ModelMixin
from user.models import UserRoleChoices


class ClientProfile(ModelMixin):
    user = models.OneToOneField(
        "user.User",
        on_delete=models.CASCADE,
        limit_choices_to={"role": UserRoleChoices.CLIENT},
        related_name="client_profile",
    )
    company_name = models.CharField(max_length=255, blank=True, default="")
    phones = ArrayField(models.CharField(max_length=15), blank=True, null=True)
    address = models.TextField(blank=True, default="")
    website = models.URLField(blank=True, null=True)
    email = models.EmailField(unique=True, blank=True, null=True)


class BrandKit(ModelMixin):
    user = models.ForeignKey(
        "user.User",
        on_delete=models.CASCADE,
        limit_choices_to={"role": UserRoleChoices.CLIENT, "superior": None},
        related_name="brand_kits",
        help_text="Primary Client User.",
    )
    tone = models.CharField(
        choices=(
            ("professional", "Professional"),
            ("friendly", "Friendly"),
            ("playful", "Playful"),
            ("funny", "Funny"),
            ("serious", "Serious"),
            ("creative", "Creative"),
        ),
        max_length=24,
    )
    design_style = models.CharField(
        choices=(
            ("minimalist", "Minimalist"),
            ("modern", "Modern"),
            ("classic", "Classic"),
            ("bold", "Bold"),
            ("elegant", "Elegant"),
        ),
        max_length=24,
    )
    colors = models.JSONField(
        default=dict,
        help_text="""{
            "primary": ["#FFFFFF", "#000000"],
            "secondary":['#FFFFFF", "#000000" ],
            "accent":['#FFFFFF', '#000000' ],
            "background":['#FFFFFF', '#000000']
        }""",
    )
    font_choices = ArrayField(
        models.CharField(max_length=128, blank=True), blank=True, null=True
    )
