"""
Slack integration models for storing workspace connections, channels, and messages.
"""
from django.db import models
from django.conf import settings
from app.utils.mixins.models import ModelMixin
from project.models import Project


class SlackAccount(ModelMixin):
    """
    Slack workspace account - stores OAuth connection info for a workspace.
    Links a user to their connected Slack workspace with encrypted access token.
    """
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='slack_accounts',
        help_text="User who connected this Slack workspace"
    )
    workspace_id = models.CharField(
        max_length=255,
        db_index=True,
        help_text="Slack workspace/team ID"
    )
    workspace_name = models.CharField(
        max_length=255,
        help_text="Slack workspace/team name"
    )
    access_token = models.TextField(
        help_text="Encrypted Slack bot access token"
    )
    token_type = models.CharField(
        max_length=50,
        default="Bearer",
        help_text="OAuth token type"
    )
    bot_user_id = models.CharField(
        max_length=255,
        blank=True,
        null=True,
        help_text="Slack bot user ID for this installation"
    )
    team_name = models.CharField(
        max_length=255,
        blank=True,
        null=True,
        help_text="Slack team name (same as workspace_name)"
    )

    class Meta:
        db_table = 'integration_slack_accounts'
        verbose_name = 'Slack Account'
        verbose_name_plural = 'Slack Accounts'
        unique_together = [['user', 'workspace_id']]
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['user', 'workspace_id']),
            models.Index(fields=['workspace_id']),
        ]

    def __str__(self):
        return f"{self.workspace_name} ({self.user.email})"


class SlackChannel(ModelMixin):
    """
    Slack channel - stores channel info and monitoring status.
    Tracks which channels to actively fetch messages from.
    """
    account = models.ForeignKey(
        SlackAccount,
        on_delete=models.CASCADE,
        related_name='channels',
        help_text="Slack account this channel belongs to"
    )
    channel_id = models.CharField(
        max_length=255,
        db_index=True,
        help_text="Slack channel ID"
    )
    channel_name = models.CharField(
        max_length=255,
        help_text="Slack channel name"
    )
    is_private = models.BooleanField(
        default=False,
        help_text="Whether this is a private channel"
    )
    is_monitoring = models.BooleanField(
        default=False,
        db_index=True,
        help_text="Whether to actively fetch messages from this channel"
    )
    last_fetched_at = models.DateTimeField(
        blank=True,
        null=True,
        help_text="When messages were last fetched from this channel"
    )
    last_message_ts = models.CharField(
        max_length=255,
        blank=True,
        null=True,
        help_text="Slack timestamp of the last message fetched (for incremental fetching)"
    )

    class Meta:
        db_table = 'integration_slack_channels'
        verbose_name = 'Slack Channel'
        verbose_name_plural = 'Slack Channels'
        unique_together = [['account', 'channel_id']]
        ordering = ['channel_name']
        indexes = [
            models.Index(fields=['account', 'channel_id']),
            models.Index(fields=['channel_id']),
            models.Index(fields=['is_monitoring']),
        ]

    def __str__(self):
        return f"#{self.channel_name} ({self.account.workspace_name})"


class SlackMessage(ModelMixin):
    """
    Slack message - stores fetched messages from monitored channels.
    Captures message content, metadata, and thread information.
    """
    channel = models.ForeignKey(
        SlackChannel,
        on_delete=models.CASCADE,
        related_name='messages',
        help_text="Channel this message belongs to (for received messages)",
        null=True,
        blank=True,
    )
    workspace = models.CharField(
        max_length=8,
        choices=[('lfb', 'LFB'), ('hb', 'HB')],
        help_text="Which Slack workspace this message is for",
        null=True,
        blank=True,
    )
    slack_user_id = models.CharField(
        max_length=255,
        blank=True,
        null=True,
        help_text="Slack user ID who sent the message"
    )
    slack_user_name = models.CharField(
        max_length=255,
        blank=True,
        null=True,
        help_text="Slack user name/display name"
    )
    message_text = models.TextField(
        blank=True,
        null=True,
        help_text="Message text content"
    )
    message_ts = models.CharField(
        max_length=255,
        db_index=True,
        help_text="Slack message timestamp (unique ID)"
    )
    thread_ts = models.CharField(
        max_length=255,
        blank=True,
        null=True,
        db_index=True,
        help_text="Slack thread timestamp (if message is in a thread)"
    )
    raw_json = models.JSONField(
        blank=True,
        null=True,
        help_text="Full Slack message payload for reference"
    )
    is_outbound = models.BooleanField(
        default=False,
        help_text="True if this message was sent by Bravo (outbound), False if received (inbound)"
    )

    class Meta:
        db_table = 'integration_slack_messages'
        verbose_name = 'Slack Message'
        verbose_name_plural = 'Slack Messages'
        unique_together = [['channel', 'message_ts']]
        ordering = ['-message_ts']
        indexes = [
            models.Index(fields=['channel', 'message_ts']),
            models.Index(fields=['message_ts']),
            models.Index(fields=['thread_ts']),
        ]

    def __str__(self):
        preview = self.message_text[:50] if self.message_text else "No text"
        return f"Message by {self.slack_user_name or 'Unknown'}: {preview}"


class ProjectSlackChannel(ModelMixin):
    """
    Links a Slack channel to a Project.
    One project can only have one connected Slack channel.
    Tracks which workspace/channel should receive notifications for a specific project.
    """
    project = models.OneToOneField(
        Project,
        on_delete=models.CASCADE,
        related_name='slack_channel_link',
        help_text="Project this Slack channel is connected to"
    )
    slack_channel = models.ForeignKey(
        SlackChannel,
        on_delete=models.CASCADE,
        related_name='project_links',
        help_text="Slack channel connected to this project"
    )

    class Meta:
        db_table = 'integration_project_slack_channels'
        verbose_name = 'Project Slack Channel'
        verbose_name_plural = 'Project Slack Channels'
        indexes = [
            models.Index(fields=['project']),
            models.Index(fields=['slack_channel']),
        ]

    def __str__(self):
        return f"{self.project.name} -> #{self.slack_channel.channel_name}"