from django.db import models
from django.utils import timezone
from app.utils.mixins.models import ModelMixin


class VendorFollowup(ModelMixin):
    class ChannelChoices(models.TextChoices):
        EMAIL = "email", "Email"
        PHONE = "phone", "Phone"
        PORTAL = "portal", "Portal"
        SLACK = "slack", "Slack"

    order = models.ForeignKey(
        "purchase_order.Order",
        on_delete=models.CASCADE,
        related_name="followups",
    )
    attempt_number = models.PositiveIntegerField(
        help_text="Which follow-up attempt this is (1, 2, 3, etc.)"
    )
    channel = models.CharField(
        max_length=10,
        choices=ChannelChoices.choices,
        default=ChannelChoices.EMAIL,
    )
    content = models.TextField(
        blank=True,
        default="",
        help_text="The follow-up message content (email body or slack message)",
    )
    sent_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="When the follow-up was actually sent (null if proposed/draft)",
    )
    response_received = models.BooleanField(
        default=False,
        help_text="Whether vendor responded to this follow-up",
    )
    response_notes = models.TextField(
        blank=True,
        default="",
        help_text="Notes about vendor response if any",
    )

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "Vendor Follow-up"
        verbose_name_plural = "Vendor Follow-ups"

    def __str__(self):
        return f"Follow-up #{self.attempt_number} for {self.order.po_number}"


class VendorFollowUpAction(ModelMixin):
    class ActionTypeChoices(models.TextChoices):
        SEND_EMAIL = "send_email", "Send Email"
        SEND_SLACK = "send_slack", "Send Slack"

    class StateChoices(models.TextChoices):
        PROPOSED = "proposed", "Proposed"
        APPROVED = "approved", "Approved"
        SENT = "sent", "Sent"
        SKIPPED = "skipped", "Skipped"
        FAILED = "failed", "Failed"

    order = models.ForeignKey(
        "purchase_order.Order",
        on_delete=models.CASCADE,
        related_name="followup_actions",
    )
    action_type = models.CharField(
        max_length=20,
        choices=ActionTypeChoices.choices,
    )
    state = models.CharField(
        max_length=20,
        choices=StateChoices.choices,
        default=StateChoices.PROPOSED,
    )
    parameters = models.JSONField(
        default=dict,
        help_text="Action parameters (to, subject, body, channel, message, etc.)",
    )
    related_followup = models.ForeignKey(
        VendorFollowup,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="actions",
    )
    sent_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="When this action was executed",
    )
    error_message = models.TextField(
        blank=True,
        default="",
        help_text="Error message if action failed",
    )

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "Vendor Follow-up Action"
        verbose_name_plural = "Vendor Follow-up Actions"

    def __str__(self):
        return f"{self.action_type} - {self.order.po_number} - {self.state}"