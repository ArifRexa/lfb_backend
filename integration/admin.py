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
        'watch_status_badge',
        'email_stats',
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
        'email_stats_detail',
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
        ('Email Statistics', {
            'fields': (
                'email_stats_detail',
            ),
            'description': 'Summary of emails, threads, and pipeline status for this account.'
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
        if obj.user:
            url = reverse('admin:user_user_change', args=[obj.user.id])
            return format_html('<a href="{}">{}</a>', url, obj.user.email)
        return '-'
    user_link.short_description = 'User'

    def sender_count(self, obj):
        count = obj.sender_links.filter(is_active=True).count()
        if count > 0:
            url = reverse('admin:integration_projectgmailsender_changelist')
            return format_html('<a href="{}?gmail_account__id={}">{} senders</a>', url, obj.id, count)
        return '0'
    sender_count.short_description = 'Senders'

    def watch_status_badge(self, obj):
        """Show watch expiration status with color."""
        if not obj.is_watching:
            return format_html('<span style="color: #6c757d;">Off</span>')
        if obj.watch_expiration:
            from django.utils import timezone
            remaining = obj.watch_expiration - timezone.now()
            days = remaining.days
            if days < 1:
                color = '#dc3545'
                label = 'Expiring!'
            elif days < 3:
                color = '#ffc107'
                label = f'{days}d left'
            else:
                color = '#28a745'
                label = f'{days}d left'
            return format_html(
                '<span style="background: {}; color: white; padding: 2px 6px; border-radius: 3px; font-size: 11px;">{}</span>',
                color, label
            )
        return format_html('<span style="color: #ffc107;">No expiry</span>')
    watch_status_badge.short_description = 'Watch'

    def email_stats(self, obj):
        """Compact email stats for list view."""
        total = GmailEmail.objects.filter(gmail_account=obj, is_active=True).count()
        threaded = GmailEmail.objects.filter(gmail_account=obj, is_active=True, email_thread__isnull=False).count()
        indexed = GmailEmail.objects.filter(gmail_account=obj, is_active=True, is_indexed=True).count()
        url = reverse('admin:integration_gmailemail_changelist')
        return format_html(
            '<a href="{}?gmail_account__id={}">{}</a> / {}T / {}I',
            url, obj.id, total, threaded, indexed,
        )
    email_stats.short_description = 'Emails/Thread/Index'

    def email_stats_detail(self, obj):
        """Detailed email stats for detail view."""
        total = GmailEmail.objects.filter(gmail_account=obj, is_active=True).count()
        threaded = GmailEmail.objects.filter(gmail_account=obj, is_active=True, email_thread__isnull=False).count()
        linked_client = GmailEmail.objects.filter(gmail_account=obj, is_active=True, client__isnull=False).count()
        linked_project = GmailEmail.objects.filter(gmail_account=obj, is_active=True, project__isnull=False).count()
        indexed = GmailEmail.objects.filter(gmail_account=obj, is_active=True, is_indexed=True).count()
        ai_processed = GmailEmail.objects.filter(gmail_account=obj, is_active=True, is_processed_by_ai=True).count()
        with_attachments = GmailEmail.objects.filter(gmail_account=obj, is_active=True, attachments_count__gt=0).count()
        threads = EmailThread.objects.filter(emails__gmail_account=obj).distinct().count()

        not_threaded = total - threaded
        not_indexed = total - indexed

        return format_html(
            '<table style="border-collapse:collapse;">'
            '<tr><td style="padding:3px 12px 3px 0;"><strong>Total Emails</strong></td><td>{}</td></tr>'
            '<tr><td style="padding:3px 12px 3px 0;"><strong>Threads</strong></td><td>{}</td></tr>'
            '<tr><td style="padding:3px 12px 3px 0;"><strong>With Thread</strong></td>'
            '<td><span style="color:#28a745;">{}</span> '
            '/ <span style="color:{};">{} without</span></td></tr>'
            '<tr><td style="padding:3px 12px 3px 0;"><strong>Client Linked</strong></td>'
            '<td><span style="color:#28a745;">{}</span> / {} unlinked</td></tr>'
            '<tr><td style="padding:3px 12px 3px 0;"><strong>Project Linked</strong></td>'
            '<td><span style="color:#28a745;">{}</span> / {} unlinked</td></tr>'
            '<tr><td style="padding:3px 12px 3px 0;"><strong>Meilisearch Indexed</strong></td>'
            '<td><span style="color:#28a745;">{}</span> '
            '/ <span style="color:{};">{} not indexed</span></td></tr>'
            '<tr><td style="padding:3px 12px 3px 0;"><strong>AI Processed</strong></td><td>{}</td></tr>'
            '<tr><td style="padding:3px 12px 3px 0;"><strong>With Attachments</strong></td><td>{}</td></tr>'
            '</table>',
            total, threads,
            threaded, '#dc3545' if not_threaded > 0 else '#28a745', not_threaded,
            linked_client, total - linked_client,
            linked_project, total - linked_project,
            indexed, '#dc3545' if not_indexed > 0 else '#28a745', not_indexed,
            ai_processed, with_attachments,
        )
    email_stats_detail.short_description = 'Email Statistics'

    def token_preview(self, obj):
        if obj.access_token:
            preview = obj.access_token[:50] + '...' if len(obj.access_token) > 50 else obj.access_token
            return format_html(
                '<code style="background: #f4f4f4; padding: 5px; display: block;">{}</code>',
                preview
            )
        return '-'
    token_preview.short_description = 'Encrypted Access Token'

    def refresh_token_preview(self, obj):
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
        'email_stats',
        'has_client_mapping',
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
        'mapping_status',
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
        ('Mapping Status', {
            'fields': (
                'mapping_status',
            ),
            'description': 'Shows whether this sender has auto-linking mappings configured.'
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
        'trigger_fetch',
    ]

    def project_link(self, obj):
        if obj.project:
            url = reverse('admin:project_project_change', args=[obj.project.id])
            return format_html('<a href="{}">{}</a>', url, obj.project.name)
        return '-'
    project_link.short_description = 'Project'

    def sender_email_display(self, obj):
        monitoring = ' 👁' if obj.is_monitoring else ''
        if obj.sender_name:
            return format_html(
                '<strong>{}</strong><br><small>{}</small>{}',
                obj.sender_name, obj.sender_email, monitoring
            )
        return format_html('<strong>{}</strong>{}', obj.sender_email, monitoring)
    sender_email_display.short_description = 'Sender'

    def gmail_account_link(self, obj):
        if obj.gmail_account:
            url = reverse('admin:integration_gmailaccount_change', args=[obj.gmail_account.id])
            return format_html('<a href="{}">{}</a>', url, obj.gmail_account.email_address)
        return '-'
    gmail_account_link.short_description = 'Gmail Account'

    def email_stats(self, obj):
        """Show total / threaded / indexed counts."""
        total = obj.emails.filter(is_active=True).count()
        if total == 0:
            return '0'
        threaded = obj.emails.filter(is_active=True, email_thread__isnull=False).count()
        indexed = obj.emails.filter(is_active=True, is_indexed=True).count()
        url = reverse('admin:integration_gmailemail_changelist')
        return format_html(
            '<a href="{}?project_sender__id={}">{}</a> ({} T, {} I)',
            url, obj.id, total, threaded, indexed,
        )
    email_stats.short_description = 'Emails (Thread, Index)'

    def has_client_mapping(self, obj):
        """Check if sender email has a SenderClientMapping."""
        exists = SenderClientMapping.objects.filter(
            sender_email__iexact=obj.sender_email, is_active=True
        ).exists()
        if exists:
            return format_html('<span style="color:#28a745;">Yes</span>')
        return format_html('<span style="color:#dc3545;">No</span>')
    has_client_mapping.short_description = 'Client Map'

    def mapping_status(self, obj):
        """Show client and project mapping details."""
        sender = obj.sender_email.lower()
        client_map = SenderClientMapping.objects.filter(
            sender_email__iexact=sender, is_active=True
        ).select_related('client').first()
        project_map = SenderProjectMapping.objects.filter(
            sender_email__iexact=sender, is_active=True
        ).select_related('project').first()

        parts = []
        if client_map:
            url = reverse('admin:user_user_change', args=[client_map.client.id])
            auto = ' (auto)' if client_map.is_auto_mapped else ' (manual)'
            parts.append(format_html(
                'Client: <a href="{}">{}</a>{}', url, client_map.client.name, auto
            ))
        else:
            parts.append(format_html('<span style="color:#dc3545;">No client mapping</span>'))

        if project_map:
            url = reverse('admin:project_project_change', args=[project_map.project.id])
            parts.append(format_html('Project: <a href="{}">{}</a>', url, project_map.project.name))
        else:
            parts.append(format_html(
                'Project: via ProjectGmailSender -> <strong>{}</strong>',
                obj.project.name if obj.project else 'None'
            ))

        return format_html('<br>'.join(str(p) for p in parts))
    mapping_status.short_description = 'Auto-Link Mappings'

    def enable_monitoring(self, request, queryset):
        updated = queryset.update(is_monitoring=True)
        self.message_user(request, f'{updated} sender(s) monitoring enabled.')
    enable_monitoring.short_description = 'Enable monitoring for selected senders'

    def disable_monitoring(self, request, queryset):
        updated = queryset.update(is_monitoring=False)
        self.message_user(request, f'{updated} sender(s) monitoring disabled.')
    disable_monitoring.short_description = 'Disable monitoring for selected senders'

    def trigger_fetch(self, request, queryset):
        """Trigger email fetch for selected senders."""
        from integration.tasks import fetch_emails_for_sender_task
        count = 0
        for sender in queryset:
            fetch_emails_for_sender_task.delay(sender.id)
            count += 1
        self.message_user(request, f'Queued fetch for {count} sender(s).')
    trigger_fetch.short_description = 'Fetch emails now'


class HasAttachmentsFilter(admin.SimpleListFilter):
    title = 'has attachments'
    parameter_name = 'has_attachments'

    def lookups(self, request, model_admin):
        return [
            ('yes', 'With attachments'),
            ('no', 'Without attachments'),
        ]

    def queryset(self, request, queryset):
        if self.value() == 'yes':
            return queryset.filter(attachments_count__gt=0)
        if self.value() == 'no':
            return queryset.filter(attachments_count=0)
        return queryset


@admin.register(GmailEmail)
class GmailEmailAdmin(admin.ModelAdmin):
    """Admin interface for GmailEmail model - primary verification dashboard."""

    list_display = [
        'id',
        'subject_display',
        'sender_display',
        'client_link',
        'project_link',
        'thread_link',
        'attachments_badge',
        'indexed_badge',
        'ai_badge',
        'received_at',
    ]

    list_filter = [
        'processing_status',
        'is_processed_by_ai',
        'is_indexed',
        ('email_thread', admin.EmptyFieldListFilter),
        ('client', admin.EmptyFieldListFilter),
        ('project', admin.EmptyFieldListFilter),
        HasAttachmentsFilter,
        'received_at',
        'gmail_account__email_address',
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
        'attachments_display',
        'pipeline_checklist',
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
        ('Pipeline Status', {
            'fields': (
                'pipeline_checklist',
            ),
            'description': 'Verification checklist showing whether each pipeline step completed.'
        }),
        ('Linking', {
            'fields': (
                'client',
                'project',
                'email_thread',
                'project_sender',
            ),
            'description': 'Auto-linked via SenderClientMapping / SenderProjectMapping / thread propagation.'
        }),
        ('Content', {
            'fields': (
                'subject',
                'body_text_display',
                'body_html_display',
            )
        }),
        ('Attachments', {
            'fields': (
                'attachments_count',
                'attachments_display',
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
        'run_full_pipeline',
        'reprocess_with_ai',
        'reindex_in_meilisearch',
        'mark_as_completed',
    ]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return True

    def subject_display(self, obj):
        if obj.subject:
            return format_html('<strong>{}</strong>', obj.subject[:80])
        return format_html('<em>No subject</em>')
    subject_display.short_description = 'Subject'

    def sender_display(self, obj):
        if obj.sender_name:
            return format_html(
                '<strong>{}</strong><br><small>{}</small>',
                obj.sender_name, obj.sender_email
            )
        return obj.sender_email
    sender_display.short_description = 'From'

    def indexed_badge(self, obj):
        if obj.is_indexed:
            return format_html('<span style="color:#28a745;">Yes</span>')
        return format_html('<span style="color:#dc3545;">No</span>')
    indexed_badge.short_description = 'Indexed'
    indexed_badge.admin_order_field = 'is_indexed'

    def ai_badge(self, obj):
        if obj.is_processed_by_ai:
            return format_html('<span style="color:#28a745;">Yes</span>')
        status = obj.processing_status
        if status == 'failed':
            return format_html('<span style="color:#dc3545;">Failed</span>')
        if status == 'processing':
            return format_html('<span style="color:#17a2b8;">Running</span>')
        return format_html('<span style="color:#dc3545;">No</span>')
    ai_badge.short_description = 'AI'
    ai_badge.admin_order_field = 'is_processed_by_ai'

    def client_link(self, obj):
        if obj.client:
            url = reverse('admin:user_user_change', args=[obj.client.id])
            return format_html('<a href="{}">{}</a>', url, obj.client.name)
        return format_html('<span style="color:#ccc;">-</span>')
    client_link.short_description = 'Client'

    def project_link(self, obj):
        project = obj.project or (obj.project_sender.project if obj.project_sender else None)
        if project:
            url = reverse('admin:project_project_change', args=[project.id])
            source = 'direct' if obj.project else 'via sender'
            return format_html('<a href="{}" title="{}">{}</a>', url, source, project.name)
        return format_html('<span style="color:#ccc;">-</span>')
    project_link.short_description = 'Project'

    def thread_link(self, obj):
        if obj.email_thread:
            url = reverse('admin:integration_emailthread_change', args=[obj.email_thread.id])
            count = obj.email_thread.message_count
            return format_html('<a href="{}">#{} ({}msg)</a>', url, obj.email_thread.id, count)
        elif obj.thread_id:
            # Thread ID exists but no EmailThread record - threading not working
            return format_html(
                '<span style="color:#dc3545;" title="Gmail thread_id exists but no EmailThread created">'
                'Missing!</span>'
            )
        return format_html('<span style="color:#ccc;">-</span>')
    thread_link.short_description = 'Thread'

    def attachments_badge(self, obj):
        if obj.attachments_count == 0:
            return '-'
        meta = obj.attachments_metadata or []
        saved = sum(1 for a in meta if a.get('asset_id'))
        if saved == obj.attachments_count:
            color = '#28a745'
        elif saved > 0:
            color = '#ffc107'
        else:
            color = '#dc3545'
        return format_html(
            '<span style="background:{}; color:white; padding:2px 6px; border-radius:3px; font-size:11px;">'
            '{}/{} saved</span>',
            color, saved, obj.attachments_count,
        )
    attachments_badge.short_description = 'Attachments'

    def pipeline_checklist(self, obj):
        """Full pipeline verification checklist for detail view."""
        def check(ok, label, detail=''):
            icon = '&#10004;' if ok else '&#10008;'
            color = '#28a745' if ok else '#dc3545'
            detail_html = f' <small style="color:#666;">({detail})</small>' if detail else ''
            return f'<div style="padding:4px 0;"><span style="color:{color}; font-size:16px;">{icon}</span> {label}{detail_html}</div>'

        checks = []

        # 1. Threading
        has_thread = obj.email_thread_id is not None
        thread_detail = ''
        if has_thread:
            thread_detail = f'EmailThread #{obj.email_thread.id}, {obj.email_thread.message_count} messages'
        elif obj.thread_id:
            thread_detail = f'gmail thread_id={obj.thread_id} but no EmailThread record'
        checks.append(check(has_thread, 'Thread Created', thread_detail))

        # 2. Client linked
        has_client = obj.client_id is not None
        client_detail = obj.client.name if has_client else ''
        checks.append(check(has_client, 'Client Auto-Linked', client_detail))

        # 3. Project linked
        has_project = obj.project_id is not None
        project_detail = ''
        if has_project:
            project_detail = obj.project.name
        elif obj.project_sender:
            project_detail = f'via project_sender -> {obj.project_sender.project.name}'
        checks.append(check(has_project, 'Project Auto-Linked', project_detail))

        # 4. Attachments downloaded
        if obj.attachments_count > 0:
            meta = obj.attachments_metadata or []
            saved = [a for a in meta if a.get('asset_id')]
            all_saved = len(saved) == obj.attachments_count
            att_detail = f'{len(saved)}/{obj.attachments_count} saved as Assets'
            if saved:
                asset_ids = ', '.join(f'#{a["asset_id"]}' for a in saved)
                att_detail += f' [{asset_ids}]'
            checks.append(check(all_saved, 'Attachments Downloaded', att_detail))
        else:
            checks.append(check(True, 'Attachments Downloaded', 'No attachments'))

        # 5. Meilisearch indexed
        checks.append(check(obj.is_indexed, 'Meilisearch Indexed'))

        # 6. AI processed
        ai_detail = obj.processing_status
        checks.append(check(obj.is_processed_by_ai, 'AI Processed', ai_detail))

        return format_html(''.join(checks))
    pipeline_checklist.short_description = 'Pipeline Checklist'

    def attachments_display(self, obj):
        """Display attachments with links to Assets."""
        meta = obj.attachments_metadata
        if not meta:
            return format_html('<em>No attachment data</em>')

        rows = []
        for a in meta:
            asset_id = a.get('asset_id')
            filename = a.get('filename', '?')
            mime = a.get('mime_type', '')
            size = a.get('size', 0)
            if asset_id:
                url = reverse('admin:library_asset_change', args=[asset_id])
                asset_link = format_html('<a href="{}">Asset #{}</a>', url, asset_id)
            else:
                asset_link = format_html('<span style="color:#dc3545;">Not saved</span>')
            rows.append(
                f'<tr><td style="padding:3px 8px;">{filename}</td>'
                f'<td style="padding:3px 8px;">{mime}</td>'
                f'<td style="padding:3px 8px;">{size:,} bytes</td>'
                f'<td style="padding:3px 8px;">{asset_link}</td></tr>'
            )
        return format_html(
            '<table style="border-collapse:collapse;">'
            '<tr style="background:#f4f4f4;"><th style="padding:3px 8px; text-align:left;">Filename</th>'
            '<th style="padding:3px 8px; text-align:left;">Type</th>'
            '<th style="padding:3px 8px; text-align:left;">Size</th>'
            '<th style="padding:3px 8px; text-align:left;">Asset</th></tr>'
            '{}</table>',
            mark_safe(''.join(rows)),
        )
    attachments_display.short_description = 'Attachments Detail'

    def body_text_display(self, obj):
        if obj.body_text:
            preview = obj.body_text[:500] + '...' if len(obj.body_text) > 500 else obj.body_text
            return format_html(
                '<pre style="background: #f4f4f4; padding: 10px; overflow: auto; max-height: 300px; white-space: pre-wrap;">{}</pre>',
                preview
            )
        return format_html('<em>No plain text body</em>')
    body_text_display.short_description = 'Body (Plain Text)'

    def body_html_display(self, obj):
        if obj.body_html:
            preview = obj.body_html[:500] + '...' if len(obj.body_html) > 500 else obj.body_html
            return format_html(
                '<pre style="background: #f4f4f4; padding: 10px; overflow: auto; max-height: 300px; white-space: pre-wrap;">{}</pre>',
                preview
            )
        return format_html('<em>No HTML body</em>')
    body_html_display.short_description = 'Body (HTML)'

    def raw_headers_display(self, obj):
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
        if obj.ai_processing_result:
            import json
            formatted = json.dumps(obj.ai_processing_result, indent=2, ensure_ascii=False)
            return format_html(
                '<pre style="background: #f4f4f4; padding: 10px; overflow: auto; max-height: 500px;">{}</pre>',
                formatted
            )
        return format_html('<em>Not processed yet</em>')
    ai_processing_result_display.short_description = 'AI Processing Result'

    def run_full_pipeline(self, request, queryset):
        """Run full pipeline (attachments + Meilisearch + AI) for selected emails."""
        from integration.tasks import process_new_email_pipeline_task
        count = 0
        for email in queryset:
            process_new_email_pipeline_task.delay(email.id)
            count += 1
        self.message_user(request, f'Queued {count} email(s) for full pipeline processing.')
    run_full_pipeline.short_description = 'Run full pipeline (attachments + index + AI)'

    def reprocess_with_ai(self, request, queryset):
        from integration.tasks import process_email_with_ai_task
        count = 0
        for email in queryset:
            process_email_with_ai_task.delay(email.id)
            count += 1
        self.message_user(request, f'Queued {count} email(s) for AI reprocessing.')
    reprocess_with_ai.short_description = 'Reprocess with AI agent only'

    def reindex_in_meilisearch(self, request, queryset):
        """Re-index selected emails in Meilisearch."""
        from integration.search import add_or_update_email_document
        from integration.search.types import EmailDocument
        count = 0
        for email in queryset.select_related('client', 'project'):
            try:
                meta = email.attachments_metadata or []
                doc = EmailDocument(
                    id=email.id,
                    message_id=email.message_id,
                    thread_id=email.thread_id,
                    subject=email.subject or "",
                    body_text=email.body_text or "",
                    sender_email=email.sender_email,
                    sender_name=email.sender_name or "",
                    client_id=email.client_id,
                    client_name=email.client.name if email.client else "",
                    project_id=email.project_id,
                    project_name=email.project.name if email.project else "",
                    received_at=email.received_at,
                    has_attachments=email.attachments_count > 0,
                    attachments_count=email.attachments_count,
                    attachment_names=" ".join(a.get("filename", "") for a in meta if a.get("filename")),
                    attachment_types=[a.get("mime_type", "") for a in meta if a.get("mime_type")],
                    attachment_asset_ids=[a["asset_id"] for a in meta if a.get("asset_id")],
                    is_processed_by_ai=email.is_processed_by_ai,
                )
                add_or_update_email_document(doc)
                email.is_indexed = True
                email.save(update_fields=['is_indexed'])
                count += 1
            except Exception as e:
                self.message_user(request, f'Failed to index email {email.id}: {e}', level='error')
        self.message_user(request, f'Re-indexed {count} email(s) in Meilisearch.')
    reindex_in_meilisearch.short_description = 'Re-index in Meilisearch'

    def mark_as_completed(self, request, queryset):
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
        'watch_status_badge',
        'history_id_short',
        'email_stats',
        'is_active',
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
        'email_stats_detail',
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
        ('Email Statistics', {
            'fields': (
                'email_stats_detail',
            ),
            'description': 'Stats for emails fetched via this service account config.'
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
        if obj.credentials_json:
            preview = obj.credentials_json[:80] + '...' if len(obj.credentials_json) > 80 else obj.credentials_json
            return format_html(
                '<code style="background: #f4f4f4; padding: 5px; display: block;">{}</code>',
                preview
            )
        return '-'
    credentials_preview.short_description = 'Credentials JSON (masked)'

    def watch_status_badge(self, obj):
        if not obj.is_watching:
            return format_html('<span style="color: #6c757d;">Off</span>')
        if obj.watch_expiration:
            from django.utils import timezone
            remaining = obj.watch_expiration - timezone.now()
            days = remaining.days
            if days < 1:
                color, label = '#dc3545', 'Expiring!'
            elif days < 3:
                color, label = '#ffc107', f'{days}d left'
            else:
                color, label = '#28a745', f'{days}d left'
            return format_html(
                '<span style="background:{}; color:white; padding:2px 6px; border-radius:3px; font-size:11px;">{}</span>',
                color, label,
            )
        return format_html('<span style="color:#ffc107;">No expiry</span>')
    watch_status_badge.short_description = 'Watch'

    def history_id_short(self, obj):
        hid = obj.history_id or ''
        return hid[:15] + '...' if len(hid) > 15 else hid or '-'
    history_id_short.short_description = 'History ID'

    def email_stats(self, obj):
        """Compact stats - emails received via this service account's sentinel GmailAccount."""
        account = GmailAccount.objects.filter(email_address=obj.delegated_user_email).first()
        if not account:
            return '-'
        total = GmailEmail.objects.filter(gmail_account=account, is_active=True).count()
        threaded = GmailEmail.objects.filter(gmail_account=account, is_active=True, email_thread__isnull=False).count()
        indexed = GmailEmail.objects.filter(gmail_account=account, is_active=True, is_indexed=True).count()
        return format_html('{} / {}T / {}I', total, threaded, indexed)
    email_stats.short_description = 'Emails/Thread/Index'

    def email_stats_detail(self, obj):
        """Detailed stats for detail view."""
        account = GmailAccount.objects.filter(email_address=obj.delegated_user_email).first()
        if not account:
            return format_html('<em>No sentinel GmailAccount found for {}</em>', obj.delegated_user_email)

        total = GmailEmail.objects.filter(gmail_account=account, is_active=True).count()
        threaded = GmailEmail.objects.filter(gmail_account=account, is_active=True, email_thread__isnull=False).count()
        linked_client = GmailEmail.objects.filter(gmail_account=account, is_active=True, client__isnull=False).count()
        linked_project = GmailEmail.objects.filter(gmail_account=account, is_active=True, project__isnull=False).count()
        indexed = GmailEmail.objects.filter(gmail_account=account, is_active=True, is_indexed=True).count()
        ai_done = GmailEmail.objects.filter(gmail_account=account, is_active=True, is_processed_by_ai=True).count()
        threads = EmailThread.objects.filter(emails__gmail_account=account).distinct().count()

        account_url = reverse('admin:integration_gmailaccount_change', args=[account.id])
        emails_url = reverse('admin:integration_gmailemail_changelist')

        return format_html(
            '<p>Sentinel account: <a href="{}">{}</a> | '
            '<a href="{}?gmail_account__id={}">View all emails</a></p>'
            '<table style="border-collapse:collapse;">'
            '<tr><td style="padding:3px 12px 3px 0;"><strong>Total</strong></td><td>{}</td></tr>'
            '<tr><td style="padding:3px 12px 3px 0;"><strong>Threads</strong></td><td>{}</td></tr>'
            '<tr><td style="padding:3px 12px 3px 0;"><strong>With Thread</strong></td><td>{} / {} without</td></tr>'
            '<tr><td style="padding:3px 12px 3px 0;"><strong>Client Linked</strong></td><td>{}</td></tr>'
            '<tr><td style="padding:3px 12px 3px 0;"><strong>Project Linked</strong></td><td>{}</td></tr>'
            '<tr><td style="padding:3px 12px 3px 0;"><strong>Indexed</strong></td><td>{}</td></tr>'
            '<tr><td style="padding:3px 12px 3px 0;"><strong>AI Processed</strong></td><td>{}</td></tr>'
            '</table>',
            account_url, account.email_address,
            emails_url, account.id,
            total, threads,
            threaded, total - threaded,
            linked_client, linked_project,
            indexed, ai_done,
        )
    email_stats_detail.short_description = 'Email Statistics'


# ============================================================================
# Email Thread Admin
# ============================================================================

@admin.register(EmailThread)
class EmailThreadAdmin(admin.ModelAdmin):
    """Admin interface for EmailThread model - thread verification dashboard."""

    list_display = [
        'id',
        'gmail_thread_id_short',
        'subject_display',
        'message_count',
        'participants_display',
        'client_link',
        'project_link',
        'linking_badge',
        'last_message_at',
        'is_active',
    ]

    list_filter = [
        'auto_linked',
        ('client', admin.EmptyFieldListFilter),
        ('project', admin.EmptyFieldListFilter),
        'is_active',
        'last_message_at',
        'created_at',
    ]

    search_fields = [
        'subject',
        'gmail_thread_id',
        'participants',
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
        'thread_emails_display',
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
            ),
            'description': 'When a thread is linked, all emails in it inherit the client/project.'
        }),
        ('Emails in Thread', {
            'fields': (
                'thread_emails_display',
            ),
            'description': 'All emails in this conversation thread, newest first.'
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

    def gmail_thread_id_short(self, obj):
        """Short thread ID for list view."""
        tid = obj.gmail_thread_id or ''
        return tid[:12] + '...' if len(tid) > 12 else tid
    gmail_thread_id_short.short_description = 'Thread ID'

    def subject_display(self, obj):
        if obj.subject:
            return format_html('<strong>{}</strong>', obj.subject[:60])
        return format_html('<em>No subject</em>')
    subject_display.short_description = 'Subject'

    def participants_display(self, obj):
        """Show participants as compact list."""
        parts = obj.participants or []
        if not parts:
            return '-'
        if len(parts) <= 2:
            return ', '.join(parts)
        return format_html('{}, {} <small>+{} more</small>', parts[0], parts[1], len(parts) - 2)
    participants_display.short_description = 'Participants'

    def client_link(self, obj):
        if obj.client:
            url = reverse('admin:user_user_change', args=[obj.client.id])
            return format_html('<a href="{}">{}</a>', url, obj.client.name)
        return format_html('<span style="color:#ccc;">-</span>')
    client_link.short_description = 'Client'

    def project_link(self, obj):
        if obj.project:
            url = reverse('admin:project_project_change', args=[obj.project.id])
            return format_html('<a href="{}">{}</a>', url, obj.project.name)
        return format_html('<span style="color:#ccc;">-</span>')
    project_link.short_description = 'Project'

    def linking_badge(self, obj):
        """Show auto-linked status."""
        if obj.auto_linked:
            return format_html('<span style="background:#17a2b8; color:white; padding:2px 6px; border-radius:3px; font-size:11px;">Auto</span>')
        if obj.linked_by:
            return format_html('<span style="background:#6c757d; color:white; padding:2px 6px; border-radius:3px; font-size:11px;">Manual</span>')
        if obj.client or obj.project:
            return format_html('<span style="background:#28a745; color:white; padding:2px 6px; border-radius:3px; font-size:11px;">Linked</span>')
        return format_html('<span style="color:#dc3545;">Unlinked</span>')
    linking_badge.short_description = 'Link Status'

    def thread_emails_display(self, obj):
        """Show all emails in this thread as a table."""
        emails = GmailEmail.objects.filter(
            email_thread=obj, is_active=True,
        ).select_related('client', 'project').order_by('-received_at')

        if not emails.exists():
            return format_html('<em>No emails in this thread</em>')

        rows = []
        for e in emails:
            url = reverse('admin:integration_gmailemail_change', args=[e.id])

            # Pipeline dots
            def dot(ok):
                return f'<span style="color:{"#28a745" if ok else "#dc3545"};">{"●" if ok else "○"}</span>'

            pipeline = (
                f'{dot(e.client_id is not None)}'
                f'{dot(e.project_id is not None)}'
                f'{dot(e.is_indexed)}'
                f'{dot(e.is_processed_by_ai)}'
            )

            date_str = e.received_at.strftime('%Y-%m-%d %H:%M') if e.received_at else '?'
            subject = (e.subject or '')[:50]
            client_name = e.client.name if e.client else '-'

            rows.append(
                f'<tr>'
                f'<td style="padding:3px 8px;"><a href="{url}">#{e.id}</a></td>'
                f'<td style="padding:3px 8px;">{e.sender_email}</td>'
                f'<td style="padding:3px 8px;">{subject}</td>'
                f'<td style="padding:3px 8px;">{client_name}</td>'
                f'<td style="padding:3px 8px; font-size:14px; letter-spacing:2px;">{pipeline}</td>'
                f'<td style="padding:3px 8px;">{e.attachments_count}</td>'
                f'<td style="padding:3px 8px; white-space:nowrap;">{date_str}</td>'
                f'</tr>'
            )

        return format_html(
            '<table style="border-collapse:collapse; width:100%;">'
            '<tr style="background:#f4f4f4;">'
            '<th style="padding:3px 8px; text-align:left;">ID</th>'
            '<th style="padding:3px 8px; text-align:left;">Sender</th>'
            '<th style="padding:3px 8px; text-align:left;">Subject</th>'
            '<th style="padding:3px 8px; text-align:left;">Client</th>'
            '<th style="padding:3px 8px; text-align:left;">C/P/I/AI</th>'
            '<th style="padding:3px 8px; text-align:left;">Att</th>'
            '<th style="padding:3px 8px; text-align:left;">Date</th>'
            '</tr>{}</table>',
            mark_safe(''.join(rows)),
        )
    thread_emails_display.short_description = 'Emails in Thread'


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
        'email_count',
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
        if obj.client:
            url = reverse('admin:user_user_change', args=[obj.client.id])
            return format_html('<a href="{}">{}</a>', url, obj.client.name)
        return '-'
    client_link.short_description = 'Client'

    def mapped_by_display(self, obj):
        if obj.is_auto_mapped:
            return format_html('<span style="background:#17a2b8; color:white; padding:2px 6px; border-radius:3px; font-size:11px;">Auto</span>')
        if obj.mapped_by:
            return obj.mapped_by.email
        return '-'
    mapped_by_display.short_description = 'Mapped By'

    def email_count(self, obj):
        """Show how many emails are linked to the client via this sender."""
        count = GmailEmail.objects.filter(
            sender_email__iexact=obj.sender_email,
            client=obj.client,
            is_active=True,
        ).count()
        total_from_sender = GmailEmail.objects.filter(
            sender_email__iexact=obj.sender_email,
            is_active=True,
        ).count()
        if count == total_from_sender and count > 0:
            return format_html('<span style="color:#28a745;">{}/{}</span>', count, total_from_sender)
        elif count > 0:
            return format_html('{}/{} <small style="color:#ffc107;">(partial)</small>', count, total_from_sender)
        elif total_from_sender > 0:
            return format_html('<span style="color:#dc3545;">0/{}</span>', total_from_sender)
        return '0'
    email_count.short_description = 'Linked/Total'


@admin.register(SenderProjectMapping)
class SenderProjectMappingAdmin(admin.ModelAdmin):
    """Admin interface for SenderProjectMapping model."""

    list_display = [
        'id',
        'sender_email',
        'project_link',
        'mapped_by_display',
        'email_count',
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
        if obj.project:
            url = reverse('admin:project_project_change', args=[obj.project.id])
            return format_html('<a href="{}">{}</a>', url, obj.project.name)
        return '-'
    project_link.short_description = 'Project'

    def mapped_by_display(self, obj):
        if obj.mapped_by:
            return obj.mapped_by.email
        return format_html('<span style="color:#6c757d;">-</span>')
    mapped_by_display.short_description = 'Mapped By'

    def email_count(self, obj):
        """Show how many emails are linked to the project via this sender."""
        count = GmailEmail.objects.filter(
            sender_email__iexact=obj.sender_email,
            project=obj.project,
            is_active=True,
        ).count()
        total_from_sender = GmailEmail.objects.filter(
            sender_email__iexact=obj.sender_email,
            is_active=True,
        ).count()
        if count > 0:
            return format_html('{}/{}', count, total_from_sender)
        elif total_from_sender > 0:
            return format_html('<span style="color:#dc3545;">0/{}</span>', total_from_sender)
        return '0'
    email_count.short_description = 'Linked/Total'
