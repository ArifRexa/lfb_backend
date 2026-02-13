"""
Gmail integration models for storing account connections, sender associations, and emails.
"""
from django.db import models
from django.conf import settings
from app.utils.mixins.models import ModelMixin
from project.models import Project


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
        default=list,
        blank=True,
        help_text="Gmail API scopes for service account"
    )
    watch_expiration = models.DateTimeField(
        blank=True,
        null=True,
        help_text="When the Gmail push notification watch expires (max 7 days)"
    )
    history_id = models.CharField(
        max_length=255,
        blank=True,
        null=True,
        help_text="Last processed Gmail history ID for incremental sync"
    )
    is_watching = models.BooleanField(
        default=False,
        db_index=True,
        help_text="Whether Gmail push notifications are active"
    )

    class Meta:
        db_table = 'integration_service_account_configs'
        verbose_name = 'Service Account Config'
        verbose_name_plural = 'Service Account Configs'
        ordering = ['-created_at']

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
        related_name='gmail_accounts',
        help_text="User who connected this Gmail account"
    )
    email_address = models.EmailField(
        db_index=True,
        help_text="User's Gmail email address"
    )
    access_token = models.TextField(
        help_text="Encrypted Gmail API access token"
    )
    refresh_token = models.TextField(
        help_text="Encrypted Gmail API refresh token"
    )
    token_expiry = models.DateTimeField(
        help_text="When the access token expires (typically 1 hour)"
    )
    token_type = models.CharField(
        max_length=50,
        default="Bearer",
        help_text="OAuth token type"
    )
    watch_expiration = models.DateTimeField(
        blank=True,
        null=True,
        help_text="When the Gmail push notification watch expires (max 7 days)"
    )
    history_id = models.CharField(
        max_length=255,
        blank=True,
        null=True,
        help_text="Last processed Gmail history ID for incremental sync"
    )
    is_watching = models.BooleanField(
        default=False,
        db_index=True,
        help_text="Whether Gmail push notifications are active for this account"
    )
    is_billing_account = models.BooleanField(
        default=False,
        db_index=True,
        help_text="Whether this account is used for automated billing email processing"
    )

    class Meta:
        db_table = 'integration_gmail_accounts'
        verbose_name = 'Gmail Account'
        verbose_name_plural = 'Gmail Accounts'
        unique_together = [['user', 'email_address']]
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['user', 'email_address']),
            models.Index(fields=['email_address']),
            models.Index(fields=['is_watching']),
        ]

    def __str__(self):
        return f"{self.email_address} ({self.user.email})"


class ProjectGmailSender(ModelMixin):
    """
    Links a sender email address to a project through a Gmail account.
    When emails arrive from this sender to the Gmail account, they'll be processed
    by AI agents to create/update tasks for the associated project.
    """
    project = models.ForeignKey(
        Project,
        on_delete=models.CASCADE,
        related_name='gmail_sender_links',
        help_text="Project this sender is associated with"
    )
    gmail_account = models.ForeignKey(
        GmailAccount,
        on_delete=models.CASCADE,
        related_name='sender_links',
        help_text="Gmail account that receives emails from this sender"
    )
    sender_email = models.EmailField(
        db_index=True,
        help_text="Email address of the sender (e.g., client@company.com)"
    )
    sender_name = models.CharField(
        max_length=255,
        blank=True,
        null=True,
        help_text="Display name of the sender"
    )
    is_monitoring = models.BooleanField(
        default=True,
        db_index=True,
        help_text="Whether to actively process emails from this sender"
    )

    class Meta:
        db_table = 'integration_project_gmail_senders'
        verbose_name = 'Project Gmail Sender'
        verbose_name_plural = 'Project Gmail Senders'
        unique_together = [['project', 'gmail_account', 'sender_email']]
        ordering = ['sender_email']
        indexes = [
            models.Index(fields=['project', 'gmail_account']),
            models.Index(fields=['sender_email']),
            models.Index(fields=['is_monitoring']),
            models.Index(fields=['gmail_account', 'sender_email']),
        ]

    def __str__(self):
        return f"{self.sender_email} -> {self.project.name}"


class GmailEmail(ModelMixin):
    """
    Gmail email - stores fetched emails from monitored senders.
    Captures email content, metadata, and AI processing status.
    """

    # Processing status choices
    PENDING = 'pending'
    PROCESSING = 'processing'
    COMPLETED = 'completed'
    FAILED = 'failed'

    PROCESSING_STATUS_CHOICES = [
        (PENDING, 'Pending'),
        (PROCESSING, 'Processing'),
        (COMPLETED, 'Completed'),
        (FAILED, 'Failed'),
    ]

    gmail_account = models.ForeignKey(
        GmailAccount,
        on_delete=models.CASCADE,
        related_name='emails',
        help_text="Gmail account this email belongs to"
    )
    sender_email = models.EmailField(
        db_index=True,
        help_text="Email address of the sender (from field)"
    )
    sender_name = models.CharField(
        max_length=255,
        blank=True,
        null=True,
        help_text="Display name of the sender"
    )
    subject = models.CharField(
        max_length=500,
        blank=True,
        null=True,
        help_text="Email subject line"
    )
    body_text = models.TextField(
        blank=True,
        null=True,
        help_text="Plain text version of email body"
    )
    body_html = models.TextField(
        blank=True,
        null=True,
        help_text="HTML version of email body"
    )
    message_id = models.CharField(
        max_length=255,
        db_index=True,
        help_text="Gmail message ID (unique identifier)"
    )
    thread_id = models.CharField(
        max_length=255,
        db_index=True,
        help_text="Gmail thread ID (for grouping related emails)"
    )
    received_at = models.DateTimeField(
        db_index=True,
        help_text="When the email was received"
    )
    gmail_labels = models.JSONField(
        default=list,
        blank=True,
        help_text="Array of Gmail label IDs (INBOX, SENT, etc.)"
    )
    raw_headers = models.JSONField(
        default=dict,
        blank=True,
        help_text="Full email headers for reference"
    )
    attachments_count = models.IntegerField(
        default=0,
        help_text="Number of attachments in this email"
    )
    is_processed_by_ai = models.BooleanField(
        default=False,
        db_index=True,
        help_text="Whether AI agent has analyzed this email"
    )
    processing_status = models.CharField(
        max_length=20,
        choices=PROCESSING_STATUS_CHOICES,
        default=PENDING,
        db_index=True,
        help_text="Current AI processing status"
    )
    ai_processing_result = models.JSONField(
        default=dict,
        blank=True,
        help_text="Result from AI agent processing (tasks created, errors, etc.)"
    )
    project_sender = models.ForeignKey(
        ProjectGmailSender,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name='emails',
        help_text="Project sender this email is associated with (if any)"
    )
    # Service account + threading + linking fields
    email_thread = models.ForeignKey(
        'EmailThread',
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name='emails',
        db_column='email_thread_id',
        help_text="Email thread this message belongs to"
    )
    client = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name='gmail_emails',
        limit_choices_to={'role': 'CLIENT'},
        help_text="Client linked to this email"
    )
    project = models.ForeignKey(
        Project,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name='gmail_emails',
        help_text="Project linked to this email"
    )
    attachments_metadata = models.JSONField(
        default=list,
        blank=True,
        help_text="Attachment details with asset IDs"
    )
    is_indexed = models.BooleanField(
        default=False,
        db_index=True,
        help_text="Whether this email is indexed in Meilisearch"
    )

    class Meta:
        db_table = 'integration_gmail_emails'
        verbose_name = 'Gmail Email'
        verbose_name_plural = 'Gmail Emails'
        unique_together = [['gmail_account', 'message_id']]
        ordering = ['-received_at']
        indexes = [
            models.Index(fields=['gmail_account', 'message_id']),
            models.Index(fields=['message_id']),
            models.Index(fields=['thread_id']),
            models.Index(fields=['sender_email']),
            models.Index(fields=['is_processed_by_ai']),
            models.Index(fields=['processing_status']),
            models.Index(fields=['received_at']),
            models.Index(fields=['gmail_account', 'sender_email']),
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
    Tracks emails processed for billing purposes.
    Stores email metadata, attachment info, and processing results.

    This model is used to:
    1. Track which billing emails have been processed
    2. Store attachment metadata (PDFs downloaded for invoice extraction)
    3. Record processing results (bills created, warnings, errors)
    4. Enable reprocessing of failed emails
    """

    # Processing status choices
    PENDING = 'pending'
    PROCESSING = 'processing'
    COMPLETED = 'completed'
    FAILED = 'failed'
    SKIPPED = 'skipped'

    PROCESSING_STATUS_CHOICES = [
        (PENDING, 'Pending'),
        (PROCESSING, 'Processing'),
        (COMPLETED, 'Completed'),
        (FAILED, 'Failed'),
        (SKIPPED, 'Skipped'),
    ]

    gmail_account = models.ForeignKey(
        GmailAccount,
        on_delete=models.CASCADE,
        related_name='billing_emails',
        help_text="Gmail account this billing email belongs to"
    )
    message_id = models.CharField(
        max_length=255,
        db_index=True,
        help_text="Gmail message ID (unique identifier)"
    )
    thread_id = models.CharField(
        max_length=255,
        blank=True,
        null=True,
        help_text="Gmail thread ID"
    )
    sender_email = models.EmailField(
        db_index=True,
        help_text="Email address of the sender (vendor)"
    )
    sender_name = models.CharField(
        max_length=255,
        blank=True,
        null=True,
        help_text="Display name of the sender"
    )
    subject = models.CharField(
        max_length=500,
        blank=True,
        null=True,
        help_text="Email subject line"
    )
    received_at = models.DateTimeField(
        db_index=True,
        help_text="When the email was received"
    )

    # Attachment tracking
    attachments = models.JSONField(
        default=list,
        blank=True,
        help_text="""Array of attachment info:
        [
            {
                "filename": "invoice.pdf",
                "attachment_id": "...",
                "mime_type": "application/pdf",
                "size": 12345,
                "asset_id": 123  # After saving to Asset library
            }
        ]"""
    )

    # Processing status
    processing_status = models.CharField(
        max_length=20,
        choices=PROCESSING_STATUS_CHOICES,
        default=PENDING,
        db_index=True,
        help_text="Current processing status"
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
        }"""
    )
    processed_at = models.DateTimeField(
        blank=True,
        null=True,
        help_text="When processing was completed"
    )

    # Raw email data for reference
    raw_headers = models.JSONField(
        default=dict,
        blank=True,
        help_text="Full email headers for reference"
    )

    class Meta:
        db_table = 'integration_billing_emails'
        verbose_name = 'Billing Email'
        verbose_name_plural = 'Billing Emails'
        unique_together = [['gmail_account', 'message_id']]
        ordering = ['-received_at']
        indexes = [
            models.Index(fields=['gmail_account', 'message_id']),
            models.Index(fields=['message_id']),
            models.Index(fields=['sender_email']),
            models.Index(fields=['processing_status']),
            models.Index(fields=['received_at']),
        ]

    def __str__(self):
        subject = self.subject[:50] if self.subject else "No subject"
        return f"Billing: {self.sender_email} - {subject}"

    def get_pdf_attachments(self):
        """Get only PDF attachments."""
        return [a for a in self.attachments if a.get('mime_type') == 'application/pdf']

    def get_asset_ids(self):
        """Get all asset IDs from attachments."""
        return [a.get('asset_id') for a in self.attachments if a.get('asset_id')]

    def mark_processing(self):
        """Mark email as processing."""
        self.processing_status = self.PROCESSING
        self.save(update_fields=['processing_status'])

    def mark_completed(self, result: dict):
        """Mark email as completed with result."""
        from django.utils import timezone
        self.processing_status = self.COMPLETED
        self.processing_result = result
        self.processed_at = timezone.now()
        self.save(update_fields=['processing_status', 'processing_result', 'processed_at'])

    def mark_failed(self, error: str):
        """Mark email as failed with error."""
        from django.utils import timezone
        self.processing_status = self.FAILED
        self.processing_result = {"status": "error", "error": error}
        self.processed_at = timezone.now()
        self.save(update_fields=['processing_status', 'processing_result', 'processed_at'])

    def mark_skipped(self, reason: str):
        """Mark email as skipped with reason."""
        from django.utils import timezone
        self.processing_status = self.SKIPPED
        self.processing_result = {"status": "skipped", "reason": reason}
        self.processed_at = timezone.now()
        self.save(update_fields=['processing_status', 'processing_result', 'processed_at'])


class EmailThread(ModelMixin):
    """
    Groups emails by Gmail thread ID. Supports client/project linking.
    """
    gmail_thread_id = models.CharField(
        max_length=255,
        unique=True,
        db_index=True,
        help_text="Gmail thread ID"
    )
    subject = models.CharField(
        max_length=500,
        blank=True,
        null=True,
        help_text="Subject of the first email in thread"
    )
    last_message_at = models.DateTimeField(
        blank=True,
        null=True,
        help_text="Timestamp of most recent email in thread"
    )
    message_count = models.IntegerField(
        default=0,
        help_text="Number of emails in this thread"
    )
    client = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name='email_threads',
        limit_choices_to={'role': 'CLIENT'},
        help_text="Client linked to this thread"
    )
    project = models.ForeignKey(
        Project,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name='email_threads',
        help_text="Project linked to this thread"
    )
    auto_linked = models.BooleanField(
        default=False,
        help_text="Whether client/project was auto-linked"
    )
    linked_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name='linked_email_threads',
        help_text="Admin who manually linked this thread"
    )
    participants = models.JSONField(
        default=list,
        blank=True,
        help_text="List of email addresses in this thread"
    )

    class Meta:
        db_table = 'integration_email_threads'
        verbose_name = 'Email Thread'
        verbose_name_plural = 'Email Threads'
        ordering = ['-last_message_at']
        indexes = [
            models.Index(fields=['gmail_thread_id']),
            models.Index(fields=['client']),
            models.Index(fields=['project']),
            models.Index(fields=['last_message_at']),
        ]

    def __str__(self):
        subject = self.subject[:50] if self.subject else "No subject"
        return f"Thread: {subject} ({self.message_count} msgs)"


class SenderClientMapping(ModelMixin):
    """
    Maps a sender email to a client for auto-linking incoming emails.
    """
    sender_email = models.EmailField(
        db_index=True,
        unique=True,
        help_text="Sender email address"
    )
    client = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='sender_mappings',
        limit_choices_to={'role': 'CLIENT'},
        help_text="Client this sender maps to"
    )
    mapped_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name='created_sender_mappings',
        help_text="Admin who created this mapping (null = auto-mapped)"
    )
    is_auto_mapped = models.BooleanField(
        default=False,
        help_text="Whether this mapping was created automatically"
    )

    class Meta:
        db_table = 'integration_sender_client_mappings'
        verbose_name = 'Sender-Client Mapping'
        verbose_name_plural = 'Sender-Client Mappings'
        ordering = ['sender_email']
        indexes = [
            models.Index(fields=['sender_email']),
        ]

    def __str__(self):
        return f"{self.sender_email} → {self.client.name}"


class SenderProjectMapping(ModelMixin):
    """
    Maps a sender email to a project for auto-linking incoming emails.
    """
    sender_email = models.EmailField(
        db_index=True,
        help_text="Sender email address"
    )
    project = models.ForeignKey(
        Project,
        on_delete=models.CASCADE,
        related_name='sender_mappings',
        help_text="Project this sender maps to"
    )
    mapped_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name='created_sender_project_mappings',
        help_text="Admin who created this mapping"
    )

    class Meta:
        db_table = 'integration_sender_project_mappings'
        verbose_name = 'Sender-Project Mapping'
        verbose_name_plural = 'Sender-Project Mappings'
        unique_together = [['sender_email', 'project']]
        ordering = ['sender_email']
        indexes = [
            models.Index(fields=['sender_email']),
            models.Index(fields=['sender_email', 'project']),
        ]

    def __str__(self):
        return f"{self.sender_email} → {self.project.name}"
