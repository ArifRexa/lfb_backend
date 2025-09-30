from django.db import models

from app.utils.mixins.models import ModelMixin


class Project(ModelMixin):
    client = models.ForeignKey("user.User", on_delete=models.CASCADE)
    name = models.CharField(max_length=255, blank=False, null=False)
    description = models.TextField(blank=True, default="")
    start_date = models.DateField(blank=True, null=True)
    est_end_date = models.DateField(blank=True, null=True)
