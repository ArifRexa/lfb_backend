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
