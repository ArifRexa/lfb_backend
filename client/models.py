from django.contrib.postgres.fields import ArrayField
from django.db import models

from app.utils.mixins.models import ModelMixin
from learning.models import NameModelMixin
from user.models import UserRoleChoices

CLIENT_USER = "user.ClientUser"


class ClientProfile(ModelMixin):
    user = models.OneToOneField(
        CLIENT_USER,
        on_delete=models.CASCADE,
        limit_choices_to={"role": UserRoleChoices.CLIENT},
        related_name="client_profile",
    )
    company_name = models.CharField(max_length=255, blank=True, default="")
    phones = ArrayField(models.CharField(max_length=15), blank=True, null=True)
    address = models.TextField(blank=True, default="")
    website = models.URLField(blank=True, null=True)
    email = models.EmailField(unique=True, blank=True, null=True)


class BrandKit(NameModelMixin):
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
        blank=True,
        null=True,
        help_text="""{
            "primary": ["#FFFFFF"],
            "secondary": ["#000000"],
            "accent": ["#000000"],
            "background": ["#000000"],
        }""",
    )
    typography = models.JSONField(
        default=dict,
        blank=True,
        null=True,
        help_text="""{
            "heading": {
                "h1": {
                    "fontFamily": "Inter",
                    "fontWeight": 700,
                    "fontSize": 48,
                    "lineHeight": 56,
                    "letterSpacing": -0.02,
                    "paragraphSpacing": 0,
                    "textCase": "none",
                    "textDecoration": "none",
                }
            },
            "body": {
                "p1": {
                    "fontFamily": "Inter",
                    "fontWeight": 400,
                    "fontSize": 16,
                    "lineHeight": 24,
                    "letterSpacing": 0.01,
                    "paragraphSpacing": 8,
                    "textCase": "none",
                    "textDecoration": "none",
                }
            },
        }""",
    )


class Order(ModelMixin):
    client = models.ForeignKey(
        CLIENT_USER, on_delete=models.CASCADE, related_name="orders"
    )


class OrderItem(ModelMixin):
    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name="orders")
    product = models.ForeignKey(
        "inventory.Product", on_delete=models.CASCADE, related_name="order_items"
    )
    quantity = models.PositiveBigIntegerField()
