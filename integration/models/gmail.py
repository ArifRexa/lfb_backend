"""
Gmail integration models for storing account connections, sender associations, and emails.
"""
from django.db import models
from django.conf import settings
from app.utils.mixins.models import ModelMixin
from project.models import Project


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
