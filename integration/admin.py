"""
Django admin configuration for integration app.
"""
from django.contrib import admin
from django.utils.html import format_html
from django.urls import reverse
from django.utils.safestring import mark_safe
from integration.models import (
    SlackAccount, SlackChannel, SlackMessage, ProjectSlackChannel,
    GmailAccount, ProjectGmailSender, GmailEmail, BillingEmail,
    ServiceAccountConfig, EmailThread, SenderClientMapping, SenderProjectMapping,
)


@admin.register(SlackAccount)
class SlackAccountAdmin(admin.ModelAdmin):
    """Admin interface for SlackAccount model."""

    list_display = [
        'id',
        'workspace_name',
        'user_link',
        'workspace_id',
        'bot_user_id',
        'channel_count',
        'is_active',
        'created_at',
    ]

    list_filter = [
        'is_active',
        'created_at',
        'updated_at',
    ]

    search_fields = [
        'workspace_name',
        'workspace_id',
        'team_name',
        'bot_user_id',
        'user__email',
        'user__first_name',
        'user__last_name',
    ]

    readonly_fields = [
        'id',
        'workspace_id',
        'bot_user_id',
        'token_preview',
        'created_at',
        'updated_at',
        'created_by',
        'updated_by',
    ]

    fieldsets = (
        ('Workspace Information', {
            'fields': (
                'id',
                'user',
                'workspace_id',
                'workspace_name',
                'team_name',
                'bot_user_id',
            )
        }),
        ('Authentication', {
            'fields': (
                'token_preview',
                'token_type',
            ),
            'description': 'Access token is encrypted and cannot be displayed in full.'
        }),
        ('Status', {
            'fields': (
                'is_active',
            )
        }),
        ('Metadata', {
            'fields': (
                'created_at',
                'updated_at',
                'created_by',
                'updated_by',
            ),
            'classes': ('collapse',)
        }),
    )

    def user_link(self, obj):
        """Display user as a link to user admin."""
        if obj.user:
            url = reverse('admin:user_user_change', args=[obj.user.id])
            return format_html('<a href="{}">{}</a>', url, obj.user.email)
        return '-'
    user_link.short_description = 'User'

    def channel_count(self, obj):
        """Display count of channels for this workspace."""
        count = obj.channels.filter(is_active=True).count()
        if count > 0:
            url = reverse('admin:integration_slackchannel_changelist')
            return format_html('<a href="{}?account__id={}">{} channels</a>', url, obj.id, count)
        return '0 channels'
    channel_count.short_description = 'Channels'

    def token_preview(self, obj):
        """Display encrypted token preview."""
        if obj.access_token:
            preview = obj.access_token[:50] + '...' if len(obj.access_token) > 50 else obj.access_token
            return format_html(
                '<code style="background: #f4f4f4; padding: 5px; display: block;">{}</code>',
                preview
            )
        return '-'
    token_preview.short_description = 'Encrypted Access Token'


@admin.register(SlackChannel)
class SlackChannelAdmin(admin.ModelAdmin):
    """Admin interface for SlackChannel model."""

    list_display = [
        'id',
        'channel_name_display',
        'workspace_link',
        'channel_id',
        'is_private',
        'is_monitoring',
        'message_count',
        'last_fetched_at',
        'is_active',
    ]

    list_filter = [
        'is_private',
        'is_monitoring',
        'is_active',
        'last_fetched_at',
        'created_at',
        'account__workspace_name',
    ]

    search_fields = [
        'channel_name',
        'channel_id',
        'account__workspace_name',
        'account__workspace_id',
    ]

    readonly_fields = [
        'id',
        'channel_id',
        'last_message_ts',
        'created_at',
        'updated_at',
        'created_by',
        'updated_by',
    ]

    fieldsets = (
        ('Channel Information', {
            'fields': (
                'id',
                'account',
                'channel_id',
                'channel_name',
                'is_private',
            )
        }),
        ('Monitoring Settings', {
            'fields': (
                'is_monitoring',
                'last_fetched_at',
                'last_message_ts',
            )
        }),
        ('Status', {
            'fields': (
                'is_active',
            )
        }),
        ('Metadata', {
            'fields': (
                'created_at',
                'updated_at',
                'created_by',
                'updated_by',
            ),
            'classes': ('collapse',)
        }),
    )

    actions = [
        'enable_monitoring',
        'disable_monitoring',
        'activate_channels',
        'deactivate_channels',
    ]

    def channel_name_display(self, obj):
        """Display channel name with icon."""
        icon = '🔒' if obj.is_private else '#'
        monitoring = ' 👁️' if obj.is_monitoring else ''
        return format_html('{} <strong>{}</strong>{}', icon, obj.channel_name, monitoring)
    channel_name_display.short_description = 'Channel'

    def workspace_link(self, obj):
        """Display workspace as a link."""
        if obj.account:
            url = reverse('admin:integration_slackaccount_change', args=[obj.account.id])
            return format_html('<a href="{}">{}</a>', url, obj.account.workspace_name)
        return '-'
    workspace_link.short_description = 'Workspace'

    def message_count(self, obj):
        """Display count of messages for this channel."""
        count = obj.messages.filter(is_active=True).count()
        if count > 0:
            url = reverse('admin:integration_slackmessage_changelist')
            return format_html('<a href="{}?channel__id={}">{} messages</a>', url, obj.id, count)
        return '0 messages'
    message_count.short_description = 'Messages'

    def enable_monitoring(self, request, queryset):
        """Bulk action to enable monitoring for selected channels."""
        updated = queryset.update(is_monitoring=True)
        self.message_user(request, f'{updated} channel(s) monitoring enabled.')
    enable_monitoring.short_description = 'Enable monitoring for selected channels'

    def disable_monitoring(self, request, queryset):
        """Bulk action to disable monitoring for selected channels."""
        updated = queryset.update(is_monitoring=False)
        self.message_user(request, f'{updated} channel(s) monitoring disabled.')
    disable_monitoring.short_description = 'Disable monitoring for selected channels'

    def activate_channels(self, request, queryset):
        """Bulk action to activate selected channels."""
        updated = queryset.update(is_active=True)
        self.message_user(request, f'{updated} channel(s) activated.')
    activate_channels.short_description = 'Activate selected channels'

    def deactivate_channels(self, request, queryset):
        """Bulk action to deactivate selected channels."""
        updated = queryset.update(is_active=False)
        self.message_user(request, f'{updated} channel(s) deactivated.')
    deactivate_channels.short_description = 'Deactivate selected channels'


@admin.register(SlackMessage)
class SlackMessageAdmin(admin.ModelAdmin):
    """Admin interface for SlackMessage model."""

    list_display = [
        'id',
        'channel_link',
        'user_info',
        'message_preview',
        'message_ts',
        'is_thread',
        'created_at',
    ]

    list_filter = [
        'channel__channel_name',
        'channel__account__workspace_name',
        'created_at',
        'thread_ts',
    ]

    search_fields = [
        'message_text',
        'slack_user_name',
        'slack_user_id',
        'message_ts',
        'channel__channel_name',
    ]

    readonly_fields = [
        'id',
        'channel',
        'slack_user_id',
        'slack_user_name',
        'message_text',
        'message_ts',
        'thread_ts',
        'raw_json_display',
        'created_at',
        'updated_at',
        'created_by',
        'updated_by',
    ]

    fieldsets = (
        ('Message Information', {
            'fields': (
                'id',
                'channel',
                'message_ts',
                'thread_ts',
            )
        }),
        ('User Information', {
            'fields': (
                'slack_user_id',
                'slack_user_name',
            )
        }),
        ('Content', {
            'fields': (
                'message_text',
            )
        }),
        ('Raw Data', {
            'fields': (
                'raw_json_display',
            ),
            'classes': ('collapse',)
        }),
        ('Metadata', {
            'fields': (
                'created_at',
                'updated_at',
                'created_by',
                'updated_by',
            ),
            'classes': ('collapse',)
        }),
    )

    def has_add_permission(self, request):
        """Disable manual message creation."""
        return False

    def has_change_permission(self, request, obj=None):
        """Make messages read-only."""
        return False

    def channel_link(self, obj):
        """Display channel as a link."""
        if obj.channel:
            url = reverse('admin:integration_slackchannel_change', args=[obj.channel.id])
            icon = '🔒' if obj.channel.is_private else '#'
            return format_html(
                '{} <a href="{}">{}</a>',
                icon,
                url,
                obj.channel.channel_name
            )
        return '-'
    channel_link.short_description = 'Channel'

    def user_info(self, obj):
        """Display user information."""
        if obj.slack_user_name:
            return format_html(
                '<strong>{}</strong><br><small>{}</small>',
                obj.slack_user_name,
                obj.slack_user_id or 'Unknown ID'
            )
        elif obj.slack_user_id:
            return obj.slack_user_id
        return 'Unknown User'
    user_info.short_description = 'User'

    def message_preview(self, obj):
        """Display message text preview."""
        if obj.message_text:
            preview = obj.message_text[:100] + '...' if len(obj.message_text) > 100 else obj.message_text
            return format_html('<div style="max-width: 400px;">{}</div>', preview)
        return format_html('<em>No text</em>')
    message_preview.short_description = 'Message'

    def is_thread(self, obj):
        """Display if message is part of a thread."""
        if obj.thread_ts:
            return format_html('🧵 Thread')
        return '-'
    is_thread.short_description = 'Thread'

    def raw_json_display(self, obj):
        """Display formatted JSON data."""
        if obj.raw_json:
            import json
            formatted = json.dumps(obj.raw_json, indent=2, ensure_ascii=False)
            return format_html(
                '<pre style="background: #f4f4f4; padding: 10px; overflow: auto; max-height: 500px;">{}</pre>',
                formatted
            )
        return '-'
    raw_json_display.short_description = 'Raw Slack Message JSON'


@admin.register(ProjectSlackChannel)
class ProjectSlackChannelAdmin(admin.ModelAdmin):
    """Admin interface for ProjectSlackChannel model."""

    list_display = [
        'id',
        'project_link',
        'channel_link',
        'workspace_link',
        'is_active',
        'created_at',
    ]

    list_filter = [
        'is_active',
        'created_at',
        'slack_channel__account__workspace_name',
    ]

    search_fields = [
        'project__name',
        'slack_channel__channel_name',
        'slack_channel__account__workspace_name',
    ]

    readonly_fields = [
        'id',
        'created_at',
        'updated_at',
        'created_by',
        'updated_by',
    ]

    fieldsets = (
        ('Connection Information', {
            'fields': (
                'id',
                'project',
                'slack_channel',
            )
        }),
        ('Status', {
            'fields': (
                'is_active',
            )
        }),
        ('Metadata', {
            'fields': (
                'created_at',
                'updated_at',
                'created_by',
                'updated_by',
            ),
            'classes': ('collapse',)
        }),
    )

    def project_link(self, obj):
        """Display project as a link."""
        if obj.project:
            url = reverse('admin:project_project_change', args=[obj.project.id])
            return format_html('<a href="{}">{}</a>', url, obj.project.name)
        return '-'
    project_link.short_description = 'Project'

    def channel_link(self, obj):
        """Display channel as a link."""
        if obj.slack_channel:
            url = reverse('admin:integration_slackchannel_change', args=[obj.slack_channel.id])
            icon = '🔒' if obj.slack_channel.is_private else '#'
            return format_html('{} <a href="{}">{}</a>', icon, url, obj.slack_channel.channel_name)
        return '-'
    channel_link.short_description = 'Slack Channel'

    def workspace_link(self, obj):
        """Display workspace as a link."""
        if obj.slack_channel and obj.slack_channel.account:
            url = reverse('admin:integration_slackaccount_change', args=[obj.slack_channel.account.id])
            return format_html('<a href="{}">{}</a>', url, obj.slack_channel.account.workspace_name)
        return '-'
    workspace_link.short_description = 'Workspace'


# ============================================================================
# Gmail Admin
# ============================================================================

@admin.register(GmailAccount)
class GmailAccountAdmin(admin.ModelAdmin):
    """Admin interface for GmailAccount model."""

    list_display = [
        'id',
        'email_address',
        'user_link',
        'is_watching',
        'is_billing_account',
        'token_expiry',
        'watch_expiration',
        'sender_count',
        'is_active',
        'created_at',
    ]

    list_filter = [
        'is_watching',
        'is_active',
        'is_billing_account',
        'token_expiry',
        'watch_expiration',
        'created_at',
        'updated_at',
    ]

    search_fields = [
        'email_address',
        'user__email',
        'user__first_name',
        'user__last_name',
    ]

    readonly_fields = [
        'id',
        'email_address',
        'token_preview',
        'refresh_token_preview',
        'history_id',
        'created_at',
        'updated_at',
        'created_by',
        'updated_by',
    ]

    fieldsets = (
        ('Gmail Account Information', {
            'fields': (
                'id',
                'user',
                'email_address',
            )
        }),
        ('Authentication', {
            'fields': (
                'token_preview',
                'refresh_token_preview',
                'token_type',
                'token_expiry',
            ),
            'description': 'Tokens are encrypted and cannot be displayed in full.'
        }),
        ('Push Notifications', {
            'fields': (
                'is_watching',
                'is_billing_account',
                'watch_expiration',
                'history_id',
            )
        }),
        ('Status', {
            'fields': (
                'is_active',
            )
        }),
        ('Metadata', {
            'fields': (
                'created_at',
                'updated_at',
                'created_by',
                'updated_by',
            ),
            'classes': ('collapse',)
        }),
    )

    def user_link(self, obj):
        """Display user as a link to user admin."""
        if obj.user:
            url = reverse('admin:user_user_change', args=[obj.user.id])
            return format_html('<a href="{}">{}</a>', url, obj.user.email)
        return '-'
    user_link.short_description = 'User'

    def sender_count(self, obj):
        """Display count of sender links for this account."""
        count = obj.sender_links.filter(is_active=True).count()
        if count > 0:
            url = reverse('admin:integration_projectgmailsender_changelist')
            return format_html('<a href="{}?gmail_account__id={}">{} senders</a>', url, obj.id, count)
        return '0 senders'
    sender_count.short_description = 'Senders'

    def token_preview(self, obj):
        """Display encrypted token preview."""
        if obj.access_token:
            preview = obj.access_token[:50] + '...' if len(obj.access_token) > 50 else obj.access_token
            return format_html(
                '<code style="background: #f4f4f4; padding: 5px; display: block;">{}</code>',
                preview
            )
        return '-'
    token_preview.short_description = 'Encrypted Access Token'

    def refresh_token_preview(self, obj):
        """Display encrypted refresh token preview."""
        if obj.refresh_token:
            preview = obj.refresh_token[:50] + '...' if len(obj.refresh_token) > 50 else obj.refresh_token
            return format_html(
                '<code style="background: #f4f4f4; padding: 5px; display: block;">{}</code>',
                preview
            )
        return '-'
    refresh_token_preview.short_description = 'Encrypted Refresh Token'


@admin.register(ProjectGmailSender)
class ProjectGmailSenderAdmin(admin.ModelAdmin):
    """Admin interface for ProjectGmailSender model."""

    list_display = [
        'id',
        'project_link',
        'sender_email_display',
        'gmail_account_link',
        'is_monitoring',
        'email_count',
        'is_active',
        'created_at',
    ]

    list_filter = [
        'is_monitoring',
        'is_active',
        'created_at',
        'gmail_account__email_address',
    ]

    search_fields = [
        'sender_email',
        'sender_name',
        'project__name',
        'gmail_account__email_address',
    ]

    readonly_fields = [
        'id',
        'created_at',
        'updated_at',
        'created_by',
        'updated_by',
    ]

    fieldsets = (
        ('Connection Information', {
            'fields': (
                'id',
                'project',
                'gmail_account',
            )
        }),
        ('Sender Information', {
            'fields': (
                'sender_email',
                'sender_name',
            )
        }),
        ('Monitoring Settings', {
            'fields': (
                'is_monitoring',
            )
        }),
        ('Status', {
            'fields': (
                'is_active',
            )
        }),
        ('Metadata', {
            'fields': (
                'created_at',
                'updated_at',
                'created_by',
                'updated_by',
            ),
            'classes': ('collapse',)
        }),
    )

    actions = [
        'enable_monitoring',
        'disable_monitoring',
    ]

    def project_link(self, obj):
        """Display project as a link."""
        if obj.project:
            url = reverse('admin:project_project_change', args=[obj.project.id])
            return format_html('<a href="{}">{}</a>', url, obj.project.name)
        return '-'
    project_link.short_description = 'Project'

    def sender_email_display(self, obj):
        """Display sender email with name."""
        monitoring = ' 👁️' if obj.is_monitoring else ''
        if obj.sender_name:
            return format_html(
                '<strong>{}</strong><br><small>{}</small>{}',
                obj.sender_name,
                obj.sender_email,
                monitoring
            )
        return format_html('<strong>{}</strong>{}', obj.sender_email, monitoring)
    sender_email_display.short_description = 'Sender'

    def gmail_account_link(self, obj):
        """Display Gmail account as a link."""
        if obj.gmail_account:
            url = reverse('admin:integration_gmailaccount_change', args=[obj.gmail_account.id])
            return format_html('<a href="{}">{}</a>', url, obj.gmail_account.email_address)
        return '-'
    gmail_account_link.short_description = 'Gmail Account'

    def email_count(self, obj):
        """Display count of emails from this sender."""
        count = obj.emails.filter(is_active=True).count()
        if count > 0:
            url = reverse('admin:integration_gmailemail_changelist')
            return format_html('<a href="{}?project_sender__id={}">{} emails</a>', url, obj.id, count)
        return '0 emails'
    email_count.short_description = 'Emails'

    def enable_monitoring(self, request, queryset):
        """Bulk action to enable monitoring for selected senders."""
        updated = queryset.update(is_monitoring=True)
        self.message_user(request, f'{updated} sender(s) monitoring enabled.')
    enable_monitoring.short_description = 'Enable monitoring for selected senders'

    def disable_monitoring(self, request, queryset):
        """Bulk action to disable monitoring for selected senders."""
        updated = queryset.update(is_monitoring=False)
        self.message_user(request, f'{updated} sender(s) monitoring disabled.')
    disable_monitoring.short_description = 'Disable monitoring for selected senders'


@admin.register(GmailEmail)
class GmailEmailAdmin(admin.ModelAdmin):
    """Admin interface for GmailEmail model."""

    list_display = [
        'id',
        'subject_display',
        'sender_display',
        'client_link',
        'project_link',
        'thread_link',
        'processing_status',
        'is_processed_by_ai',
        'is_indexed',
        'attachments_count',
        'received_at',
    ]

    list_filter = [
        'processing_status',
        'is_processed_by_ai',
        'is_indexed',
        'received_at',
        'gmail_account__email_address',
        'client',
        'project',
    ]

    search_fields = [
        'subject',
        'body_text',
        'sender_email',
        'sender_name',
        'message_id',
        'thread_id',
    ]

    readonly_fields = [
        'id',
        'gmail_account',
        'sender_email',
        'sender_name',
        'subject',
        'body_text_display',
        'body_html_display',
        'message_id',
        'thread_id',
        'received_at',
        'gmail_labels',
        'raw_headers_display',
        'attachments_count',
        'attachments_metadata',
        'ai_processing_result_display',
        'project_sender',
        'is_indexed',
        'created_at',
        'updated_at',
        'created_by',
        'updated_by',
    ]

    fieldsets = (
        ('Email Information', {
            'fields': (
                'id',
                'gmail_account',
                'message_id',
                'thread_id',
                'received_at',
                'gmail_labels',
            )
        }),
        ('Sender Information', {
            'fields': (
                'sender_email',
                'sender_name',
            )
        }),
        ('Linking (Service Account)', {
            'fields': (
                'client',
                'project',
                'email_thread',
            ),
            'description': 'Auto-linked via SenderClientMapping / SenderProjectMapping when emails arrive.'
        }),
        ('Linking (OAuth Legacy)', {
            'fields': (
                'project_sender',
            ),
            'classes': ('collapse',),
            'description': 'Legacy OAuth-based project-sender link.'
        }),
        ('Content', {
            'fields': (
                'subject',
                'body_text_display',
                'body_html_display',
                'attachments_count',
                'attachments_metadata',
            )
        }),
        ('AI Processing', {
            'fields': (
                'processing_status',
                'is_processed_by_ai',
                'is_indexed',
                'ai_processing_result_display',
            )
        }),
        ('Raw Data', {
            'fields': (
                'raw_headers_display',
            ),
            'classes': ('collapse',)
        }),
        ('Metadata', {
            'fields': (
                'created_at',
                'updated_at',
                'created_by',
                'updated_by',
            ),
            'classes': ('collapse',)
        }),
    )

    actions = [
        'reprocess_with_ai',
        'mark_as_completed',
    ]

    def has_add_permission(self, request):
        """Disable manual email creation."""
        return False

    def has_change_permission(self, request, obj=None):
        """Allow editing linking fields (client, project, thread)."""
        return True

    def subject_display(self, obj):
        """Display email subject."""
        if obj.subject:
            return format_html('<strong>{}</strong>', obj.subject[:80])
        return format_html('<em>No subject</em>')
    subject_display.short_description = 'Subject'

    def sender_display(self, obj):
        """Display sender information."""
        if obj.sender_name:
            return format_html(
                '<strong>{}</strong><br><small>{}</small>',
                obj.sender_name,
                obj.sender_email
            )
        return obj.sender_email
    sender_display.short_description = 'From'

    def gmail_account_link(self, obj):
        """Display Gmail account as a link."""
        if obj.gmail_account:
            url = reverse('admin:integration_gmailaccount_change', args=[obj.gmail_account.id])
            return format_html('<a href="{}">{}</a>', url, obj.gmail_account.email_address)
        return '-'
    gmail_account_link.short_description = 'Gmail Account'

    def client_link(self, obj):
        """Display linked client."""
        if obj.client:
            url = reverse('admin:user_user_change', args=[obj.client.id])
            return format_html('<a href="{}">{}</a>', url, obj.client.name)
        return '-'
    client_link.short_description = 'Client'

    def project_link(self, obj):
        """Display linked project (service account direct link or legacy project_sender)."""
        project = obj.project or (obj.project_sender.project if obj.project_sender else None)
        if project:
            url = reverse('admin:project_project_change', args=[project.id])
            return format_html('<a href="{}">{}</a>', url, project.name)
        return '-'
    project_link.short_description = 'Project'

    def thread_link(self, obj):
        """Display linked email thread."""
        if obj.email_thread:
            url = reverse('admin:integration_emailthread_change', args=[obj.email_thread.id])
            return format_html('<a href="{}">Thread #{}</a>', url, obj.email_thread.id)
        return '-'
    thread_link.short_description = 'Thread'

    def body_text_display(self, obj):
        """Display plain text body."""
        if obj.body_text:
            preview = obj.body_text[:500] + '...' if len(obj.body_text) > 500 else obj.body_text
            return format_html(
                '<pre style="background: #f4f4f4; padding: 10px; overflow: auto; max-height: 300px; white-space: pre-wrap;">{}</pre>',
                preview
            )
        return format_html('<em>No plain text body</em>')
    body_text_display.short_description = 'Body (Plain Text)'

    def body_html_display(self, obj):
        """Display HTML body."""
        if obj.body_html:
            preview = obj.body_html[:500] + '...' if len(obj.body_html) > 500 else obj.body_html
            return format_html(
                '<pre style="background: #f4f4f4; padding: 10px; overflow: auto; max-height: 300px; white-space: pre-wrap;">{}</pre>',
                preview
            )
        return format_html('<em>No HTML body</em>')
    body_html_display.short_description = 'Body (HTML)'

    def raw_headers_display(self, obj):
        """Display formatted email headers."""
        if obj.raw_headers:
            import json
            formatted = json.dumps(obj.raw_headers, indent=2, ensure_ascii=False)
            return format_html(
                '<pre style="background: #f4f4f4; padding: 10px; overflow: auto; max-height: 500px;">{}</pre>',
                formatted
            )
        return '-'
    raw_headers_display.short_description = 'Email Headers'

    def ai_processing_result_display(self, obj):
        """Display AI processing results."""
        if obj.ai_processing_result:
            import json
            formatted = json.dumps(obj.ai_processing_result, indent=2, ensure_ascii=False)
            return format_html(
                '<pre style="background: #f4f4f4; padding: 10px; overflow: auto; max-height: 500px;">{}</pre>',
                formatted
            )
        return format_html('<em>Not processed yet</em>')
    ai_processing_result_display.short_description = 'AI Processing Result'

    def reprocess_with_ai(self, request, queryset):
        """Bulk action to reprocess emails with AI agent."""
        from integration.tasks import process_email_with_ai_task
        count = 0
        for email in queryset:
            process_email_with_ai_task.delay(email.id)
            count += 1
        self.message_user(request, f'Queued {count} email(s) for AI reprocessing.')
    reprocess_with_ai.short_description = 'Reprocess with AI agent'

    def mark_as_completed(self, request, queryset):
        """Bulk action to mark emails as completed."""
        from integration.models.gmail import GmailEmail
        updated = queryset.update(
            processing_status=GmailEmail.COMPLETED,
            is_processed_by_ai=True
        )
        self.message_user(request, f'{updated} email(s) marked as completed.')
    mark_as_completed.short_description = 'Mark as completed'


# ============================================================================
# Billing Email Admin
# ============================================================================

@admin.register(BillingEmail)
class BillingEmailAdmin(admin.ModelAdmin):
    """Admin interface for BillingEmail model (automated billing from email)."""

    list_display = [
        'id',
        'subject_display',
        'sender_display',
        'gmail_account_link',
        'processing_status_display',
        'bills_created_display',
        'attachments_count',
        'received_at',
        'processed_at',
    ]

    list_filter = [
        'processing_status',
        'received_at',
        'processed_at',
        'gmail_account__email_address',
    ]

    search_fields = [
        'subject',
        'sender_email',
        'sender_name',
        'message_id',
        'thread_id',
    ]

    readonly_fields = [
        'id',
        'gmail_account',
        'message_id',
        'thread_id',
        'sender_email',
        'sender_name',
        'subject',
        'received_at',
        'attachments_display',
        'processing_status',
        'processing_result_display',
        'processed_at',
        'raw_headers_display',
        'created_at',
        'updated_at',
        'created_by',
        'updated_by',
    ]

    fieldsets = (
        ('Email Information', {
            'fields': (
                'id',
                'gmail_account',
                'message_id',
                'thread_id',
                'received_at',
            )
        }),
        ('Sender Information', {
            'fields': (
                'sender_email',
                'sender_name',
                'subject',
            )
        }),
        ('Attachments', {
            'fields': (
                'attachments_display',
            )
        }),
        ('Processing Status', {
            'fields': (
                'processing_status',
                'processing_result_display',
                'processed_at',
            )
        }),
        ('Raw Data', {
            'fields': (
                'raw_headers_display',
            ),
            'classes': ('collapse',)
        }),
        ('Metadata', {
            'fields': (
                'created_at',
                'updated_at',
                'created_by',
                'updated_by',
            ),
            'classes': ('collapse',)
        }),
    )

    actions = [
        'reprocess_billing_emails',
        'mark_as_pending',
    ]

    def has_add_permission(self, request):
        """Disable manual billing email creation."""
        return False

    def subject_display(self, obj):
        """Display email subject."""
        if obj.subject:
            return format_html('<strong>{}</strong>', obj.subject[:60])
        return format_html('<em>No subject</em>')
    subject_display.short_description = 'Subject'

    def sender_display(self, obj):
        """Display sender information."""
        if obj.sender_name:
            return format_html(
                '<strong>{}</strong><br><small>{}</small>',
                obj.sender_name,
                obj.sender_email
            )
        return obj.sender_email
    sender_display.short_description = 'From'

    def gmail_account_link(self, obj):
        """Display Gmail account as a link."""
        if obj.gmail_account:
            url = reverse('admin:integration_gmailaccount_change', args=[obj.gmail_account.id])
            icon = '💰' if obj.gmail_account.is_billing_account else '📧'
            return format_html('{} <a href="{}">{}</a>', icon, url, obj.gmail_account.email_address)
        return '-'
    gmail_account_link.short_description = 'Gmail Account'

    def processing_status_display(self, obj):
        """Display processing status with color."""
        status_colors = {
            'pending': '#ffc107',    # Yellow
            'processing': '#17a2b8', # Blue
            'completed': '#28a745',  # Green
            'failed': '#dc3545',     # Red
            'skipped': '#6c757d',    # Gray
        }
        color = status_colors.get(obj.processing_status, '#6c757d')
        return format_html(
            '<span style="background: {}; color: white; padding: 3px 8px; border-radius: 3px;">{}</span>',
            color,
            obj.get_processing_status_display()
        )
    processing_status_display.short_description = 'Status'

    def bills_created_display(self, obj):
        """Display count of bills created from this email."""
        if obj.processing_result and obj.processing_result.get('bills_created'):
            bill_ids = obj.processing_result['bills_created']
            count = len(bill_ids)
            if count > 0:
                # Link to bills admin
                return format_html(
                    '<a href="{}?id__in={}">{} bill(s)</a>',
                    reverse('admin:billing_bill_changelist'),
                    ','.join(str(b) for b in bill_ids),
                    count
                )
        return '-'
    bills_created_display.short_description = 'Bills'

    def attachments_count(self, obj):
        """Display count of attachments."""
        count = len(obj.attachments) if obj.attachments else 0
        pdf_count = len(obj.get_pdf_attachments())
        if count > 0:
            return format_html('{} ({} PDFs)', count, pdf_count)
        return '0'
    attachments_count.short_description = 'Attachments'

    def attachments_display(self, obj):
        """Display attachments with links to assets."""
        if not obj.attachments:
            return format_html('<em>No attachments</em>')

        html_parts = ['<ul style="margin: 0; padding-left: 20px;">']
        for att in obj.attachments:
            asset_id = att.get('asset_id')
            filename = att.get('filename', 'Unknown')
            mime_type = att.get('mime_type', '')
            size = att.get('size', 0)

            if asset_id:
                asset_link = format_html(
                    '<a href="{}">Asset #{}</a>',
                    reverse('admin:library_asset_change', args=[asset_id]),
                    asset_id
                )
                html_parts.append(
                    f'<li><strong>{filename}</strong> ({mime_type}, {size} bytes) - {asset_link}</li>'
                )
            else:
                html_parts.append(
                    f'<li><strong>{filename}</strong> ({mime_type}, {size} bytes) - <em>Not saved</em></li>'
                )
        html_parts.append('</ul>')
        return format_html(''.join(html_parts))
    attachments_display.short_description = 'Attachments'

    def processing_result_display(self, obj):
        """Display processing result as formatted JSON."""
        if obj.processing_result:
            import json
            formatted = json.dumps(obj.processing_result, indent=2, ensure_ascii=False)
            return format_html(
                '<pre style="background: #f4f4f4; padding: 10px; overflow: auto; max-height: 400px;">{}</pre>',
                formatted
            )
        return format_html('<em>No result yet</em>')
    processing_result_display.short_description = 'Processing Result'

    def raw_headers_display(self, obj):
        """Display formatted email headers."""
        if obj.raw_headers:
            import json
            formatted = json.dumps(obj.raw_headers, indent=2, ensure_ascii=False)
            return format_html(
                '<pre style="background: #f4f4f4; padding: 10px; overflow: auto; max-height: 500px;">{}</pre>',
                formatted
            )
        return '-'
    raw_headers_display.short_description = 'Email Headers'

    def reprocess_billing_emails(self, request, queryset):
        """Bulk action to reprocess billing emails."""
        from integration.tasks import process_single_billing_account_task
        count = 0
        for billing_email in queryset:
            # Reset status to pending
            billing_email.processing_status = BillingEmail.PENDING
            billing_email.processing_result = {}
            billing_email.processed_at = None
            billing_email.save(update_fields=['processing_status', 'processing_result', 'processed_at'])
            count += 1
        self.message_user(request, f'Reset {count} email(s) to pending status. Run billing task to reprocess.')
    reprocess_billing_emails.short_description = 'Reset and reprocess selected emails'

    def mark_as_pending(self, request, queryset):
        """Bulk action to mark emails as pending."""
        updated = queryset.update(
            processing_status=BillingEmail.PENDING,
            processing_result={},
            processed_at=None
        )
        self.message_user(request, f'{updated} email(s) marked as pending.')
    mark_as_pending.short_description = 'Mark as pending (reset status)'


# ============================================================================
# Service Account Config Admin
# ============================================================================

@admin.register(ServiceAccountConfig)
class ServiceAccountConfigAdmin(admin.ModelAdmin):
    """Admin interface for ServiceAccountConfig model."""

    list_display = [
        'id',
        'delegated_user_email',
        'service_account_email',
        'is_watching',
        'is_active',
        'watch_expiration',
        'created_at',
    ]

    list_filter = [
        'is_active',
        'is_watching',
        'created_at',
    ]

    search_fields = [
        'delegated_user_email',
        'service_account_email',
    ]

    readonly_fields = [
        'id',
        'credentials_preview',
        'history_id',
        'created_at',
        'updated_at',
        'created_by',
        'updated_by',
    ]

    fieldsets = (
        ('Service Account Info', {
            'fields': (
                'id',
                'service_account_email',
                'delegated_user_email',
                'credentials_preview',
                'scopes',
            )
        }),
        ('Watch Status', {
            'fields': (
                'is_watching',
                'watch_expiration',
                'history_id',
            )
        }),
        ('Status', {
            'fields': (
                'is_active',
            )
        }),
        ('Metadata', {
            'fields': (
                'created_at',
                'updated_at',
                'created_by',
                'updated_by',
            ),
            'classes': ('collapse',)
        }),
    )

    def credentials_preview(self, obj):
        """Display masked credentials preview."""
        if obj.credentials_json:
            preview = obj.credentials_json[:80] + '...' if len(obj.credentials_json) > 80 else obj.credentials_json
            return format_html(
                '<code style="background: #f4f4f4; padding: 5px; display: block;">{}</code>',
                preview
            )
        return '-'
    credentials_preview.short_description = 'Credentials JSON (masked)'


# ============================================================================
# Email Thread Admin
# ============================================================================

@admin.register(EmailThread)
class EmailThreadAdmin(admin.ModelAdmin):
    """Admin interface for EmailThread model."""

    list_display = [
        'id',
        'subject_display',
        'message_count',
        'client_link',
        'project_link',
        'auto_linked',
        'last_message_at',
        'is_active',
    ]

    list_filter = [
        'auto_linked',
        'is_active',
        'last_message_at',
        'created_at',
    ]

    search_fields = [
        'subject',
        'gmail_thread_id',
        'client__first_name',
        'client__last_name',
        'client__email',
        'project__name',
    ]

    readonly_fields = [
        'id',
        'gmail_thread_id',
        'message_count',
        'participants',
        'created_at',
        'updated_at',
        'created_by',
        'updated_by',
    ]

    fieldsets = (
        ('Thread Info', {
            'fields': (
                'id',
                'gmail_thread_id',
                'subject',
                'message_count',
                'last_message_at',
                'participants',
            )
        }),
        ('Linking', {
            'fields': (
                'client',
                'project',
                'auto_linked',
                'linked_by',
            )
        }),
        ('Status', {
            'fields': (
                'is_active',
            )
        }),
        ('Metadata', {
            'fields': (
                'created_at',
                'updated_at',
                'created_by',
                'updated_by',
            ),
            'classes': ('collapse',)
        }),
    )

    def subject_display(self, obj):
        """Display thread subject."""
        if obj.subject:
            return format_html('<strong>{}</strong>', obj.subject[:80])
        return format_html('<em>No subject</em>')
    subject_display.short_description = 'Subject'

    def client_link(self, obj):
        """Display client as a link."""
        if obj.client:
            url = reverse('admin:user_user_change', args=[obj.client.id])
            return format_html('<a href="{}">{}</a>', url, obj.client.name)
        return '-'
    client_link.short_description = 'Client'

    def project_link(self, obj):
        """Display project as a link."""
        if obj.project:
            url = reverse('admin:project_project_change', args=[obj.project.id])
            return format_html('<a href="{}">{}</a>', url, obj.project.name)
        return '-'
    project_link.short_description = 'Project'


# ============================================================================
# Sender Mapping Admin
# ============================================================================

@admin.register(SenderClientMapping)
class SenderClientMappingAdmin(admin.ModelAdmin):
    """Admin interface for SenderClientMapping model."""

    list_display = [
        'id',
        'sender_email',
        'client_link',
        'is_auto_mapped',
        'mapped_by_display',
        'is_active',
        'created_at',
    ]

    list_filter = [
        'is_auto_mapped',
        'is_active',
        'created_at',
    ]

    search_fields = [
        'sender_email',
        'client__first_name',
        'client__last_name',
        'client__email',
    ]

    readonly_fields = [
        'id',
        'created_at',
        'updated_at',
        'created_by',
        'updated_by',
    ]

    fieldsets = (
        ('Mapping Info', {
            'fields': (
                'id',
                'sender_email',
                'client',
                'is_auto_mapped',
                'mapped_by',
            )
        }),
        ('Status', {
            'fields': (
                'is_active',
            )
        }),
        ('Metadata', {
            'fields': (
                'created_at',
                'updated_at',
                'created_by',
                'updated_by',
            ),
            'classes': ('collapse',)
        }),
    )

    def client_link(self, obj):
        """Display client as a link."""
        if obj.client:
            url = reverse('admin:user_user_change', args=[obj.client.id])
            return format_html('<a href="{}">{}</a>', url, obj.client.name)
        return '-'
    client_link.short_description = 'Client'

    def mapped_by_display(self, obj):
        """Display who created this mapping."""
        if obj.is_auto_mapped:
            return format_html('<em>Auto-mapped</em>')
        if obj.mapped_by:
            return obj.mapped_by.email
        return '-'
    mapped_by_display.short_description = 'Mapped By'


@admin.register(SenderProjectMapping)
class SenderProjectMappingAdmin(admin.ModelAdmin):
    """Admin interface for SenderProjectMapping model."""

    list_display = [
        'id',
        'sender_email',
        'project_link',
        'mapped_by_display',
        'is_active',
        'created_at',
    ]

    list_filter = [
        'is_active',
        'created_at',
    ]

    search_fields = [
        'sender_email',
        'project__name',
    ]

    readonly_fields = [
        'id',
        'created_at',
        'updated_at',
        'created_by',
        'updated_by',
    ]

    fieldsets = (
        ('Mapping Info', {
            'fields': (
                'id',
                'sender_email',
                'project',
                'mapped_by',
            )
        }),
        ('Status', {
            'fields': (
                'is_active',
            )
        }),
        ('Metadata', {
            'fields': (
                'created_at',
                'updated_at',
                'created_by',
                'updated_by',
            ),
            'classes': ('collapse',)
        }),
    )

    def project_link(self, obj):
        """Display project as a link."""
        if obj.project:
            url = reverse('admin:project_project_change', args=[obj.project.id])
            return format_html('<a href="{}">{}</a>', url, obj.project.name)
        return '-'
    project_link.short_description = 'Project'

    def mapped_by_display(self, obj):
        """Display who created this mapping."""
        if obj.mapped_by:
            return obj.mapped_by.email
        return '-'
    mapped_by_display.short_description = 'Mapped By'
