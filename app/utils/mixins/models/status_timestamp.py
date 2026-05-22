from django.db import models
from django.utils import timezone


class StatusTimestampMixin(models.Model):
    """
    Stamps `{status}_at` when status changes, matching client.Order / billing.Bill.
    Override STATUS_TIMESTAMP_FIELD_MAP when the field name differs from `{status}_at`.
    """

    _old_status = ""
    STATUS_TIMESTAMP_FIELD_MAP: dict[str, str] = {}

    class Meta:
        abstract = True

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.pk:
            self._old_status = self.status

    def get_status_timestamp_field(self, status_value: str) -> str:
        return self.STATUS_TIMESTAMP_FIELD_MAP.get(status_value, f"{status_value}_at")

    def clean_status(self, value):
        if self.status != self._old_status:
            field_name = self.get_status_timestamp_field(value)
            if hasattr(self, field_name) and not getattr(self, field_name, None):
                setattr(self, field_name, timezone.now())
        return value

    def save(self, *args, **kwargs):
        result = super().save(*args, **kwargs)
        self._old_status = self.status
        return result
