from rest_framework.exceptions import ValidationError
from typing import Any
from django.contrib.postgres.fields import ArrayField
from django.db import models
from django.utils import timezone

from app.utils.mixins.models import ModelMixin
from client.constants import OrderStatusChoices
from learning.models import NameModelMixin
from user.models import UserRoleChoices

CLIENT_USER_MODEL = "user.ClientUser"
USER_MODEL = "user.User"


class ClientProfile(ModelMixin):
    user = models.OneToOneField(
        CLIENT_USER_MODEL,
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
    _old_status = ""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        if self.pk:
            self._old_status = self.status

    project = models.ForeignKey(
        "project.Project",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="sale_orders",
    )

    client = models.ForeignKey(
        CLIENT_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="sale_orders",
        null=True,
        blank=True,
    )
    status = models.CharField(
        max_length=32,
        choices=OrderStatusChoices.choices,
        default=OrderStatusChoices.PENDING,
    )

    pending_at = models.DateTimeField(auto_now_add=True, editable=False)
    confirmed_at = models.DateTimeField(null=True, blank=True, editable=False)
    in_progress_at = models.DateTimeField(null=True, blank=True, editable=False)
    delivered_at = models.DateTimeField(null=True, blank=True, editable=False)

    staffs = models.ManyToManyField(
        to=USER_MODEL, blank=True, related_name="assigned_sale_orders"
    )

    def clean_status(self, value):
        if self.status != self._old_status and not getattr(self, f"{value}_at", None):
            setattr(self, f"{value}_at", timezone.now())
        return value

    def clean_client(self, value):
        """
        if order has project, use the client from project
        """
        if self.project:
            return self.project.client
        if not value:
            raise ValidationError("Client is required.")
        return value


class OrderItem(ModelMixin):
    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name="items")
    product = models.ForeignKey(
        "inventory.Product", on_delete=models.CASCADE, related_name="so_items"
    )
    quantity = models.PositiveIntegerField()
