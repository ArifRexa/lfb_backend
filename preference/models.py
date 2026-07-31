from django.db import models

# Create your models here.
from user.models import User


class UserPreference(models.Model):
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name="preference")
    menu_preferences = models.JSONField(default=dict, blank=True)
    task_filters = models.JSONField(default=dict, blank=True)
    invoice_filters = models.JSONField(default=dict, blank=True)
    project_filters = models.JSONField(default=dict, blank=True)
    production_timeline_filters = models.JSONField(default=dict, blank=True)
    address_filters = models.JSONField(default=dict, blank=True)
