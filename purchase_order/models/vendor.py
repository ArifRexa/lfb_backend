from django.db import models
from app.utils.mixins.models import NameModelMixin


class Vendor(NameModelMixin):
    email = models.EmailField(null=True, blank=True)
    website = models.URLField(null=True, blank=True)
    phone_number = models.CharField(max_length=20, null=True, blank=True)
    address = models.TextField(null=True, blank=True)
    tax_id = models.CharField(max_length=100, null=True, blank=True)
    notes = models.TextField(null=True, blank=True)
    mailing_address = models.TextField(default="", blank=True)
