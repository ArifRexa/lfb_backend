"""
Gmail integration models for storing account connections, sender associations, and emails.
"""

from django.db import models
from django.conf import settings
from app.utils.mixins.models import ModelMixin
from project.models import Project
from user.constants import UserRoleChoices


class ProcessingStatus(models.TextChoices):
    PENDING = "pending", "Pending"
    PROCESSING = "processing", "Processing"
    COMPLETED = "completed", "Completed"
    FAILED = "failed", "Failed"
    NO_MATCH = "no_match", "No match"
    SKIPPED = "skipped", "Skipped"
    SUCCESS = "success", "Success"


class RoutingStatus(models.TextChoices):
    PENDING = "pending", "Pending Processing"
    AUTO_ROUTED = "auto_routed", "Auto-Routed"
    MANUALLY_ROUTED = "manually_routed", "Manually Routed"
    UNROUTED = "unrouted", "Unrouted"
    DISMISSED = "dismissed", "Dismissed"
    SKIPPED = "skipped", "Skipped"


class RoutingStrategy(models.TextChoices):
    SENDER_MATCH = "sender_match", "Sender → Client → Project"
    THREAD_MATCH = "thread_match", "Thread Continuation"
    CODE_MATCH = "code_match", "Code Found in Content"
    DOMAIN_MATCH = "domain_match", "Domain → Client (no project)"
    MANUAL = "manual", "Manually Routed"
    NONE = "none", "No Match"


class MappingConfidence(models.TextChoices):
    MANUAL = "manual", "Manually Confirmed"
    AUTO = "auto", "Auto-Detected"
    DOMAIN = "domain", "Domain Match Only"


class ServiceAccountConfig(ModelMixin):
    """
    Stores Google Workspace service account configuration for domain-wide delegation.
    Singleton-like: only one active config at a time.
    """

    service_account_email = models.EmailField(
        help_text="Service account email (e.g. myapp@project.iam.gserviceaccount.com)"
    )
    credentials_json = models.TextField(
        help_text="Service account JSON key (stored encrypted)"
    )
    delegated_user_email = models.EmailField(
        help_text="Workspace user to impersonate (e.g. inbox@company.com)"
    )
    is_active = models.BooleanField(
        default=True,
        db_index=True,
    )
    scopes = models.JSONField(
        default=list, blank=True, help_text="Gmail API scopes for service account"
    )
    watch_expiration = models.DateTimeField(
        blank=True,
        null=True,
        help_text="When the Gmail push notification watch expires (max 7 days)",
    )
    history_id = models.CharField(
        max_length=255,
        blank=True,
        null=True,
        help_text="Last processed Gmail history ID for incremental sync",
    )
    is_watching = models.BooleanField(
        default=False,
        db_index=True,
        help_text="Whether Gmail push notifications are active",
    )

    class Meta:
        db_table = "integration_service_account_configs"
        verbose_name = "Service Account Config"
        verbose_name_plural = "Service Account Configs"
        ordering = ["-created_at"]

    def __str__(self):
        return f"ServiceAccount: {self.delegated_user_email} ({'active' if self.is_active else 'inactive'})"


class GmailAccount(ModelMixin):
    """
    Gmail account - stores OAuth connection info for a user's Gmail account.
    Links a user to their Gmail account with encrypted access and refresh tokens.
    """

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="gmail_accounts",
        help_text="User who connected this Gmail account",
    )
    email_address = models.EmailField(
        db_index=True, help_text="User's Gmail email address"
    )
    access_token = models.TextField(help_text="Encrypted Gmail API access token")
    refresh_token = models.TextField(help_text="Encrypted Gmail API refresh token")
    token_expiry = models.DateTimeField(
        help_text="When the access token expires (typically 1 hour)"
    )
    token_type = models.CharField(
        max_length=50, default="Bearer", help_text="OAuth token type"
    )
    watch_expiration = models.DateTimeField(
        blank=True,
        null=True,
        help_text="When the Gmail push notification watch expires (max 7 days)",
    )
    history_id = models.CharField(
        max_length=255,
        blank=True,
        null=True,
        help_text="Last processed Gmail history ID for incremental sync",
    )
    is_watching = models.BooleanField(
        default=False,
        db_index=True,
        help_text="Whether Gmail push notifications are active for this account",
    )
    is_service_account = models.BooleanField(
        default=False,
        db_index=True,
        help_text="Sentinel account for service account mode (not a real OAuth account)",
    )

    class Meta:
        db_table = "integration_gmail_accounts"
        verbose_name = "Gmail Account"
        verbose_name_plural = "Gmail Accounts"
        unique_together = [["user", "email_address"]]
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["user", "email_address"]),
            models.Index(fields=["email_address"]),
            models.Index(fields=["is_watching"]),
        ]

    def __str__(self):
        return f"{self.email_address} ({self.user.email})"


class GmailEmail(ModelMixin):
    """
    Gmail email - stores fetched emails from monitored senders.
    Captures email content, metadata, and AI processing status.
    """

    gmail_account = models.ForeignKey(
        GmailAccount,
        on_delete=models.CASCADE,
        related_name="emails",
        help_text="Gmail account this email belongs to",
    )
    sender_email = models.EmailField(
        db_index=True, help_text="Email address of the sender (from field)"
    )
    sender_name = models.CharField(
        max_length=255, blank=True, null=True, help_text="Display name of the sender"
    )
    subject = models.CharField(
        max_length=500, blank=True, null=True, help_text="Email subject line"
    )
    body_text = models.TextField(
        blank=True, null=True, help_text="Plain text version of email body"
    )
    body_html = models.TextField(
        blank=True, null=True, help_text="HTML version of email body"
    )
    message_id = models.CharField(
        max_length=255, db_index=True, help_text="Gmail message ID (unique identifier)"
    )
    thread_id = models.CharField(
        max_length=255,
        db_index=True,
        help_text="Gmail thread ID (for grouping related emails)",
    )
    received_at = models.DateTimeField(
        db_index=True, help_text="When the email was received"
    )
    gmail_labels = models.JSONField(
        default=list,
        blank=True,
        help_text="Array of Gmail label IDs (INBOX, SENT, etc.)",
    )
    raw_headers = models.JSONField(
        default=dict, blank=True, help_text="Full email headers for reference"
    )
    attachments_count = models.IntegerField(
        default=0, help_text="Number of attachments in this email"
    )
    is_processed_by_ai = models.BooleanField(
        default=False,
        db_index=True,
        help_text="Whether AI agent has analyzed this email",
    )
    processing_status = models.CharField(
        max_length=20,
        choices=ProcessingStatus,
        default=ProcessingStatus.PENDING,
        db_index=True,
        help_text="Current AI processing status",
    )
    ai_processing_result = models.JSONField(
        default=dict,
        blank=True,
        help_text="Result from AI agent processing (tasks created, errors, etc.)",
    )
    # Threading + linking fields
    email_thread = models.ForeignKey(
        "EmailThread",
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="emails",
        db_column="email_thread_id",
        help_text="Email thread this message belongs to",
    )
    client = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="gmail_emails",
        limit_choices_to={"role": UserRoleChoices.CLIENT},
        help_text="Client linked to this email",
    )
    project = models.ForeignKey(
        Project,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="gmail_emails",
        help_text="Project linked to this email",
    )
    attachments_metadata = models.JSONField(
        default=list, blank=True, help_text="Attachment details with asset IDs"
    )
    is_indexed = models.BooleanField(
        default=False,
        db_index=True,
        help_text="Whether this email is indexed in Meilisearch",
    )

    # --- Email routing fields (Phase 1) ---
    routing_status = models.CharField(
        max_length=20,
        choices=RoutingStatus,
        default=RoutingStatus.PENDING,
        db_index=True,
    )
    routing_strategy = models.CharField(
        max_length=20,
        choices=RoutingStrategy,
        default=RoutingStrategy.NONE,
        blank=True,
    )
    possible_projects = models.JSONField(
        default=list,
        blank=True,
        help_text="Project IDs when routing is ambiguous",
    )
    is_outbound = models.BooleanField(default=False, db_index=True)

    # --- Task processing fields (Phase 2 will populate these) ---
    task_processed = models.BooleanField(default=False, db_index=True)
    ai_summary = models.TextField(blank=True, default="")
    action_type = models.CharField(max_length=30, blank=True, default="none")
    task_comment_added_to = models.ForeignKey(
        "project.Task",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    task_created = models.ForeignKey(
        "project.Task",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    processed_at = models.DateTimeField(null=True, blank=True)
    processed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="routed_emails",
        help_text="User who manually routed this email",
    )

    class Meta:
        db_table = "integration_gmail_emails"
        verbose_name = "Gmail Email"
        verbose_name_plural = "Gmail Emails"
        unique_together = [["gmail_account", "message_id"]]
        ordering = ["-received_at"]
        indexes = [
            models.Index(fields=["gmail_account", "message_id"]),
            models.Index(fields=["message_id"]),
            models.Index(fields=["thread_id"]),
            models.Index(fields=["sender_email"]),
            models.Index(fields=["is_processed_by_ai"]),
            models.Index(fields=["processing_status"]),
            models.Index(fields=["received_at"]),
            models.Index(fields=["gmail_account", "sender_email"]),
            models.Index(fields=["routing_status"]),
            models.Index(fields=["routing_status", "is_outbound"]),
        ]

    def __str__(self):
        subject = self.subject[:50] if self.subject else "No subject"
        return f"Email from {self.sender_email}: {subject}"

    def get_body_preview(self, max_length=200):
        """Get a preview of the email body (plain text preferred)."""
        body = self.body_text or self.body_html or ""
        if len(body) > max_length:
            return body[:max_length] + "..."
        return body


class BillingEmail(ModelMixin):
    """
    Billing tracking record linked to a GmailEmail.
    Tracks processing status and results for emails with PDF invoice attachments.
    """

    gmail_email = models.OneToOneField(
        "GmailEmail",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="billing_record",
        help_text="The GmailEmail this billing record tracks",
    )

    processing_status = models.CharField(
        max_length=20,
        choices=ProcessingStatus,
        default=ProcessingStatus.PENDING,
        db_index=True,
        help_text="Current processing status",
    )
    processing_result = models.JSONField(
        default=dict,
        blank=True,
        help_text="""Processing result:
        {
            "status": "success|no_match|error",
            "bills_created": [1, 2, 3],
            "summary": {...},
            "warnings": [...],
            "unmatched_items": [...],
            "error": "..." (if failed)
        }""",
    )
    processed_at = models.DateTimeField(
        blank=True, null=True, help_text="When processing was completed"
    )

    class Meta:
        db_table = "integration_billing_emails"
        verbose_name = "Billing Email"
        verbose_name_plural = "Billing Emails"
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["processing_status"]),
        ]

    def __str__(self):
        if self.gmail_email:
            subject = (self.gmail_email.subject or "")[:50] or "No subject"
            return f"Billing: {self.gmail_email.sender_email} - {subject}"
        return f"Billing #{self.pk} (no linked email)"

    def get_pdf_attachments(self):
        """Get only PDF attachments from linked GmailEmail."""
        if not self.gmail_email:
            return []
        return [
            a
            for a in (self.gmail_email.attachments_metadata or [])
            if a.get("mime_type") == "application/pdf"
            or a.get("filename", "").lower().endswith(".pdf")
        ]

    def get_asset_ids(self):
        """Get all asset IDs from linked GmailEmail attachments."""
        if not self.gmail_email:
            return []
        return [
            a.get("asset_id")
            for a in (self.gmail_email.attachments_metadata or [])
            if a.get("asset_id")
        ]

    def mark_processing(self):
        """Mark email as processing."""
        self.processing_status = ProcessingStatus.PROCESSING
        self.save(update_fields=["processing_status"])

    def mark_completed(self, result: dict):
        """Mark email as completed with result."""
        from django.utils import timezone

        self.processing_status = ProcessingStatus.COMPLETED
        self.processing_result = result
        self.processed_at = timezone.now()
        self.save(
            update_fields=["processing_status", "processing_result", "processed_at"]
        )

    def mark_failed(self, error: str):
        """Mark email as failed with error."""
        from django.utils import timezone

        self.processing_status = ProcessingStatus.FAILED
        self.processing_result = {"status": "error", "error": error}
        self.processed_at = timezone.now()
        self.save(
            update_fields=["processing_status", "processing_result", "processed_at"]
        )

    def mark_skipped(self, reason: str):
        """Mark email as skipped with reason."""
        from django.utils import timezone

        self.processing_status = ProcessingStatus.SKIPPED
        self.processing_result = {"status": "skipped", "reason": reason}
        self.processed_at = timezone.now()
        self.save(
            update_fields=["processing_status", "processing_result", "processed_at"]
        )


class EmailThread(ModelMixin):
    """
    Groups emails by Gmail thread ID. Supports client/project linking.
    """

    gmail_thread_id = models.CharField(
        max_length=255, unique=True, db_index=True, help_text="Gmail thread ID"
    )
    subject = models.CharField(
        max_length=500,
        blank=True,
        null=True,
        help_text="Subject of the first email in thread",
    )
    last_message_at = models.DateTimeField(
        blank=True, null=True, help_text="Timestamp of most recent email in thread"
    )
    message_count = models.IntegerField(
        default=0, help_text="Number of emails in this thread"
    )
    client = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="email_threads",
        limit_choices_to={"role": "CLIENT"},
        help_text="Client linked to this thread",
    )
    project = models.ForeignKey(
        Project,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="email_threads",
        help_text="Project linked to this thread",
    )
    auto_linked = models.BooleanField(
        default=False, help_text="Whether client/project was auto-linked"
    )
    linked_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="linked_email_threads",
        help_text="Admin who manually linked this thread",
    )
    participants = models.JSONField(
        default=list, blank=True, help_text="List of email addresses in this thread"
    )

    class Meta:
        db_table = "integration_email_threads"
        verbose_name = "Email Thread"
        verbose_name_plural = "Email Threads"
        ordering = ["-last_message_at"]
        indexes = [
            models.Index(fields=["gmail_thread_id"]),
            models.Index(fields=["client"]),
            models.Index(fields=["project"]),
            models.Index(fields=["last_message_at"]),
        ]

    def __str__(self):
        subject = self.subject[:50] if self.subject else "No subject"
        return f"Thread: {subject} ({self.message_count} msgs)"


class SenderClientMapping(ModelMixin):
    """
    Maps a sender email to a client for auto-linking incoming emails.
    """

    sender_email = models.EmailField(
        db_index=True, unique=True, help_text="Sender email address"
    )
    client = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="sender_mappings",
        limit_choices_to={"role": "CLIENT"},
        help_text="Client this sender maps to",
    )
    mapped_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="created_sender_mappings",
        help_text="Admin who created this mapping (null = auto-mapped)",
    )
    is_auto_mapped = models.BooleanField(
        default=False, help_text="Whether this mapping was created automatically"
    )

    class Meta:
        db_table = "integration_sender_client_mappings"
        verbose_name = "Sender-Client Mapping"
        verbose_name_plural = "Sender-Client Mappings"
        ordering = ["sender_email"]
        indexes = [
            models.Index(fields=["sender_email"]),
        ]

    def __str__(self):
        return f"{self.sender_email} → {self.client.name}"


class SenderProjectMapping(ModelMixin):
    """
    Maps a sender email to a project for auto-linking incoming emails.
    Learning: manual routing creates high-confidence mappings that improve future auto-routing.
    """

    sender_email = models.EmailField(db_index=True, help_text="Sender email address")
    sender_domain = models.CharField(
        max_length=255, blank=True, default="", db_index=True,
    )
    project = models.ForeignKey(
        Project,
        on_delete=models.CASCADE,
        related_name="sender_mappings",
        help_text="Project this sender maps to",
    )
    client = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="sender_project_client_mappings",
        limit_choices_to={"role": UserRoleChoices.CLIENT},
    )
    mapped_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="created_sender_project_mappings",
        help_text="Admin who created this mapping",
    )
    confidence = models.CharField(
        max_length=10,
        choices=MappingConfidence,
        default=MappingConfidence.AUTO,
    )
    times_used = models.PositiveIntegerField(default=1)
    times_accepted = models.PositiveIntegerField(
        default=0, help_text="Badge acceptances for items routed via this mapping"
    )
    times_rejected = models.PositiveIntegerField(
        default=0, help_text="Badge rejections for items routed via this mapping"
    )
    last_used = models.DateTimeField(auto_now=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        db_table = "integration_sender_project_mappings"
        verbose_name = "Sender-Project Mapping"
        verbose_name_plural = "Sender-Project Mappings"
        unique_together = [["sender_email", "project"]]
        ordering = ["sender_email"]
        indexes = [
            models.Index(fields=["sender_email"]),
            models.Index(fields=["sender_email", "project"]),
            models.Index(fields=["sender_domain"]),
        ]

    def __str__(self):
        return f"{self.sender_email} → {self.project.name}"
