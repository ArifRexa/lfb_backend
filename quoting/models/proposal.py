"""Proposal-related quoting models."""

import secrets
import uuid
from datetime import datetime, time

from django.db import models
from django.utils import timezone
from app.utils.crypto import decrypt_text, encrypt_text
from app.utils.mixins.models import ModelMixin
from project.models.catalog import MerchItem
from quoting.constants import (
    ConversionInterviewStatusChoices,
    ProposalStatusChoices,
    ProposalTemplateType,
    QuoteStatusChoices,
)

from .quote import Quote


class ProposalTemplate(models.Model):
    name = models.CharField(max_length=255)
    description = models.TextField(blank=True, default="")
    template_type = models.CharField(
        max_length=20,
        choices=ProposalTemplateType.choices,
        default=ProposalTemplateType.MERCHANDISE,
        help_text=(
            "Determines when this template is auto-selected by Bravo. "
            "Merchandise: quotes with product line items. "
            "Service: design/creative/dev quotes (fee range, no product table). "
            "Mixed: quotes with both products and service hours."
        ),
    )
    merch_items = models.ManyToManyField(
        MerchItem, related_name="proposal_templates", blank=True
    )
    thumbnail = models.ImageField(
        upload_to="quoting/proposal_templates/thumbnails/",
        null=True,
        blank=True,
    )
    html_design = models.TextField(blank=True, default="")
    json_design = models.JSONField(null=True, blank=True)
    created_by = models.ForeignKey(
        "user.User",
        on_delete=models.CASCADE,
        related_name="proposal_templates",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.name} ({self.template_type})"


class Proposal(ModelMixin):
    _old_status = ""

    PROPOSAL_TO_QUOTE_STATUS = {
        ProposalStatusChoices.DRAFT: QuoteStatusChoices.DRAFT,
        ProposalStatusChoices.SENDING: QuoteStatusChoices.SENDING,
        ProposalStatusChoices.SENT: QuoteStatusChoices.SENT,
        ProposalStatusChoices.FAILED: QuoteStatusChoices.FAILED,
        ProposalStatusChoices.APPROVED: QuoteStatusChoices.APPROVED,
        ProposalStatusChoices.REJECTED: QuoteStatusChoices.REJECTED,
        ProposalStatusChoices.REVISION: QuoteStatusChoices.REVISION_REQUESTED,
        ProposalStatusChoices.EXPIRED: QuoteStatusChoices.EXPIRED,
        ProposalStatusChoices.CONVERTED: QuoteStatusChoices.CONVERTED,
    }

    quote = models.OneToOneField(
        Quote,
        on_delete=models.CASCADE,
        related_name="proposal",
        null=True,
        blank=True,
    )
    client = models.ForeignKey(
        "user.User",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        limit_choices_to={"role": "client"},
        related_name="quoting_proposals",
    )
    code = models.CharField(max_length=32, unique=True, blank=True)
    title = models.CharField(max_length=500, blank=True, default="")
    client_email = models.EmailField()
    html_design = models.TextField(blank=True, default="")
    json_design = models.JSONField(null=True, blank=True)
    public_token = models.UUIDField(
        default=uuid.uuid4,
        unique=True,
        editable=False,
    )
    status = models.CharField(
        max_length=20,
        choices=ProposalStatusChoices.choices,
        default=ProposalStatusChoices.DRAFT,
    )
    revision_comment = models.TextField(blank=True, null=True)
    approved_at = models.DateTimeField(null=True, blank=True)
    rejected_at = models.DateTimeField(null=True, blank=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    failed_at = models.DateTimeField(null=True, blank=True, editable=False)
    revision_at = models.DateTimeField(null=True, blank=True, editable=False)
    expired_at = models.DateTimeField(null=True, blank=True, editable=False)
    converted_at = models.DateTimeField(null=True, blank=True, editable=False)
    send_error = models.TextField(blank=True, default="")
    # Optional partial-approval selections from the public approve action.
    # Null means "full approval" (all quote items/services are approved).
    approved_line_item_ids = models.JSONField(null=True, blank=True, default=None)
    approved_service_line_ids = models.JSONField(null=True, blank=True, default=None)
    expiry_date = models.DateTimeField(
        null=True,
        blank=True,
    )
    is_password_protected = models.BooleanField(default=False)
    password_encrypted = models.CharField(max_length=255, blank=True, default="")

    class Meta:
        ordering = ["-created_at"]

    # def __init__(self, *args, **kwargs):
    #     super().__init__(*args, **kwargs)
    #     if self.pk:
    #         self._old_status = self.status

    # def clean_status(self, value):
    #     """Stamp the first time the proposal enters each non-draft status."""
    #     if self.status != self._old_status:
    #         timestamp_field = f"{value}_at"
    #         if hasattr(self, timestamp_field) and not getattr(
    #             self, timestamp_field, None
    #         ):
    #             setattr(self, timestamp_field, timezone.now())
    #     return value

    # def save(self, *args, **kwargs):
    #     status_changed = self.status != self._old_status
    #     self.clean_status(self.status)

    #     # ModelMixin.full_clean() stamps the timestamp, but Django only writes
    #     # fields named in update_fields. Include the lifecycle timestamp when
    #     # callers perform a partial status update.
    #     update_fields = kwargs.get("update_fields")
    #     if status_changed and update_fields is not None:
    #         timestamp_field = f"{self.status}_at"
    #         if hasattr(self, timestamp_field):
    #             kwargs["update_fields"] = list(
    #                 dict.fromkeys([*update_fields, timestamp_field])
    #             )

    #     result = super().save(*args, **kwargs)
    #     self._old_status = self.status
    #     return result

    def __str__(self):
        return f"{self.code or f'Proposal {self.pk}'} ({self.status}) — {self.client_email}"

    @classmethod
    def generate_code(cls):
        latest = cls.objects.aggregate(max_id=models.Max("id")).get("max_id") or 0
        return f"PROP-{latest + 1:05d}"

    def save(self, *args, **kwargs):
        if not self.code:
            self.code = self.generate_code()
            update_fields = kwargs.get("update_fields")
            if update_fields is not None:
                kwargs["update_fields"] = list(
                    dict.fromkeys([*update_fields, "code"])
                )
        super().save(*args, **kwargs)

    @property
    def display_title(self) -> str:
        if self.title:
            return self.title
        if self.quote_id and self.quote.title:
            return self.quote.title
        return self.code or f"Proposal {self.pk}"

    @staticmethod
    def generate_password() -> str:
        return secrets.token_urlsafe(12)

    def set_proposal_password(self, raw_password: str) -> None:
        self.password_encrypted = encrypt_text(raw_password).decode()

    def check_proposal_password(self, raw_password: str) -> bool:
        if not self.is_password_protected or not self.password_encrypted:
            return False
        try:
            stored = decrypt_text(self.password_encrypted.encode())
        except Exception:
            return False
        return secrets.compare_digest(stored, raw_password)

    def ensure_password(self, raw_password: str | None = None) -> str | None:
        if not self.is_password_protected:
            self.password_encrypted = ""
            return None
        if raw_password:
            self.set_proposal_password(raw_password)
            return None
        if self.password_encrypted:
            return None
        generated = self.generate_password()
        self.set_proposal_password(generated)
        return generated

    @property
    def is_terminal(self) -> bool:
        return self.status in {
            ProposalStatusChoices.APPROVED,
            ProposalStatusChoices.REJECTED,
            ProposalStatusChoices.EXPIRED,
            ProposalStatusChoices.CONVERTED,
        }

    @property
    def is_converted(self) -> bool:
        if self.status == ProposalStatusChoices.CONVERTED:
            return True
        if self.quote_id is None:
            return False
        return self.quote.status == QuoteStatusChoices.CONVERTED

    @property
    def is_expired(self) -> bool:
        if self.status == ProposalStatusChoices.EXPIRED:
            return True
        if self.quote_id is not None:
            quote = self.quote
            if quote.status == QuoteStatusChoices.EXPIRED:
                return True
            if (
                quote.expiry_date
                and quote.expiry_date < timezone.now().date()
                and quote.status
                in (QuoteStatusChoices.SENT, QuoteStatusChoices.REVISION_REQUESTED)
            ):
                return True
        if (
            self.expiry_date
            and self.expiry_date < timezone.now()
            and self.status in (ProposalStatusChoices.SENT, ProposalStatusChoices.REVISION)
        ):
            return True
        return False

    def can_send(self) -> bool:
        return self.status in (
            ProposalStatusChoices.DRAFT,
            ProposalStatusChoices.FAILED,
        ) and not (self.is_expired or self.is_converted)

    def can_approve(self) -> bool:
        if self.is_expired or self.is_converted:
            return False
        if self.status == ProposalStatusChoices.APPROVED:
            return False
        if self.status == ProposalStatusChoices.REJECTED:
            return False
        return self.status in {
            ProposalStatusChoices.SENT,
            ProposalStatusChoices.REVISION,
        }

    def can_reject(self) -> bool:
        if self.is_expired or self.is_converted:
            return False
        if self.status == ProposalStatusChoices.REJECTED:
            return False
        if self.status == ProposalStatusChoices.APPROVED:
            return False
        return self.status in {
            ProposalStatusChoices.SENT,
            ProposalStatusChoices.REVISION,
        }

    def can_request_revision(self) -> bool:
        if self.is_expired or self.is_converted:
            return False
        return self.status == ProposalStatusChoices.SENT

    def sync_quote_status(self):
        if self.quote_id is None:
            return
        quote_status = self.PROPOSAL_TO_QUOTE_STATUS.get(self.status)
        if quote_status is None:
            return
        quote = self.quote
        if quote.status in (QuoteStatusChoices.CONVERTED, QuoteStatusChoices.EXPIRED):
            return
        if quote.status == quote_status:
            return
        quote.status = quote_status
        quote.save()

    def _ensure_expiry_date(self):
        if self.expiry_date is not None or self.quote_id is None:
            return
        if self.quote.expiry_date:
            default_expiry = datetime.combine(self.quote.expiry_date, time.max)
            self.expiry_date = timezone.make_aware(
                default_expiry, timezone.get_current_timezone()
            )

    def mark_sending(self):
        if not self.can_send():
            raise ValueError(f"Cannot send proposal in '{self.status}' status.")
        self.status = ProposalStatusChoices.SENDING
        self.send_error = ""
        self._ensure_expiry_date()
        self.sync_quote_status()

    def mark_sent(self):
        if self.status != ProposalStatusChoices.SENDING:
            raise ValueError(
                f"Cannot mark proposal as sent from '{self.status}' status."
            )
        self.status = ProposalStatusChoices.SENT
        self.sent_at = timezone.now()
        self.send_error = ""
        self._ensure_expiry_date()
        self.sync_quote_status()

    def mark_failed(self, error_message: str):
        if self.status != ProposalStatusChoices.SENDING:
            return
        self.status = ProposalStatusChoices.FAILED
        self.send_error = (error_message or "Unknown error")[:4000]
        self.failed_at = timezone.now()
        self.sync_quote_status()

    def mark_approved(self):
        if not self.can_approve():
            raise ValueError(self._action_error("approve"))
        self.status = ProposalStatusChoices.APPROVED
        self.approved_at = timezone.now()
        self.sync_quote_status()

    def mark_rejected(self):
        if not self.can_reject():
            raise ValueError(self._action_error("reject"))
        self.status = ProposalStatusChoices.REJECTED
        self.rejected_at = timezone.now()
        self.sync_quote_status()

    def mark_revision_requested(self, comment: str):
        if not self.can_request_revision():
            if self.is_converted:
                raise ValueError("This proposal has been converted to an order.")
            if self.is_expired:
                raise ValueError("This proposal has expired.")
            raise ValueError(
                "Revision can only be requested after the proposal has been sent."
            )
        self.status = ProposalStatusChoices.REVISION
        self.revision_comment = comment
        self.sync_quote_status()

    @classmethod
    def mark_converted_for_quote(cls, quote):
        try:
            proposal = quote.proposal
        except cls.DoesNotExist:
            return None
        if proposal.status == ProposalStatusChoices.CONVERTED:
            return proposal
        proposal.status = ProposalStatusChoices.CONVERTED
        proposal.save(update_fields=["status", "updated_at"])
        return proposal

    def _action_error(self, action: str) -> str:
        if self.is_converted:
            return "This proposal has been converted to an order."
        if self.is_expired:
            return "This proposal has expired."
        if self.status == ProposalStatusChoices.APPROVED:
            return "Proposal is already approved."
        if self.status == ProposalStatusChoices.REJECTED:
            return "Proposal is already rejected."
        if self.status in (
            ProposalStatusChoices.DRAFT,
            ProposalStatusChoices.SENDING,
            ProposalStatusChoices.FAILED,
        ):
            return f"Cannot {action} a proposal that has not been sent."
        return f"Cannot {action} proposal in '{self.status}' status."

    def clean_status(self, value):
        """Stamp the first time the proposal enters each non-draft status."""
        if self.status != self._old_status:
            timestamp_field = f"{value}_at"
            if hasattr(self, timestamp_field) and not getattr(
                self, timestamp_field, None
            ):
                setattr(self, timestamp_field, timezone.now())
        return value

# ============================================================
# Proposal Interview — Q&A intake for proposal generation
# ============================================================


class ProposalInterview(ModelMixin):
    """
    Stores answers from the 15-question proposal interview.
    Created in one shot via submit — no draft/layer state.
    """

    quote = models.OneToOneField(
        Quote,
        on_delete=models.CASCADE,
        related_name="proposal_interview",
        null=True,
        blank=True,
    )
    proposal = models.OneToOneField(
        Proposal,
        on_delete=models.SET_NULL,
        related_name="proposal_interview",
        null=True,
        blank=True,
    )
    client = models.ForeignKey(
        "user.User",
        on_delete=models.CASCADE,
        related_name="proposal_interviews",
        limit_choices_to={"role": "client"},
    )
    title = models.CharField(max_length=500, blank=True, default="")
    answers = models.JSONField(default=dict, blank=True)
    primary_type = models.CharField(max_length=50, blank=True, default="")
    generated_sections = models.JSONField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"ProposalInterview {self.pk} ({self.primary_type or 'unknown'})"

    @property
    def source(self) -> str:
        return "quote" if self.quote_id else "standalone"

    @property
    def client_email(self) -> str:
        return self.client.email if self.client else ""


# ============================================================
# Conversion Interview — Q&A gate before convert_to_order
# ============================================================


class ConversionInterview(ModelMixin):
    """
    Jana answers conversion questions after client approval, before CO/PO creation.
    """

    proposal = models.OneToOneField(
        Proposal,
        on_delete=models.CASCADE,
        related_name="conversion_interview",
    )
    quote = models.OneToOneField(
        Quote,
        on_delete=models.CASCADE,
        related_name="conversion_interview",
        null=True,
        blank=True,
    )
    status = models.CharField(
        max_length=20,
        choices=ConversionInterviewStatusChoices.choices,
        default=ConversionInterviewStatusChoices.PENDING,
    )
    questions_snapshot = models.JSONField(
        default=list,
        blank=True,
        help_text="Questions shown when the interview was created",
    )
    answers = models.JSONField(default=dict, blank=True)
    completed_by = models.ForeignKey(
        "user.User",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"ConversionInterview {self.pk} ({self.status}) proposal={self.proposal_id}"

    @property
    def is_pending(self) -> bool:
        return self.status == ConversionInterviewStatusChoices.PENDING

    @property
    def is_completed(self) -> bool:
        return self.status == ConversionInterviewStatusChoices.COMPLETED
