"""
Django admin configuration for integration app.
"""
from django.contrib import admin
from django.utils.html import format_html
from django.urls import reverse
from django.utils.safestring import mark_safe
from integration.models import SlackAccount, SlackChannel, SlackMessage, ProjectSlackChannel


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
