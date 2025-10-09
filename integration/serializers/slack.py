"""
Serializers for Slack integration models.
"""
from rest_framework import serializers
from integration.models import SlackAccount, SlackChannel, SlackMessage, ProjectSlackChannel


class SlackAccountSerializer(serializers.ModelSerializer):
    """Serializer for SlackAccount model."""

    class Meta:
        model = SlackAccount
        fields = [
            'id',
            'workspace_id',
            'workspace_name',
            'team_name',
            'bot_user_id',
            'created_at',
            'updated_at',
        ]
        read_only_fields = ['id', 'created_at', 'updated_at']


class SlackChannelSerializer(serializers.ModelSerializer):
    """Serializer for SlackChannel model."""

    workspace_name = serializers.CharField(source='account.workspace_name', read_only=True)
    workspace_id = serializers.CharField(source='account.workspace_id', read_only=True)

    class Meta:
        model = SlackChannel
        fields = [
            'id',
            'channel_id',
            'channel_name',
            'is_private',
            'is_monitoring',
            'last_fetched_at',
            'last_message_ts',
            'workspace_name',
            'workspace_id',
            'created_at',
            'updated_at',
        ]
        read_only_fields = ['id', 'channel_id', 'channel_name', 'is_private', 'created_at', 'updated_at']


class SlackChannelSelectionSerializer(serializers.Serializer):
    """Serializer for selecting channels to monitor."""

    workspace_id = serializers.CharField(required=True)
    channel_ids = serializers.ListField(
        child=serializers.CharField(),
        required=True,
        help_text="List of Slack channel IDs to monitor"
    )


class SlackMessageSerializer(serializers.ModelSerializer):
    """Serializer for SlackMessage model."""

    channel_name = serializers.CharField(source='channel.channel_name', read_only=True)
    workspace_name = serializers.CharField(source='channel.account.workspace_name', read_only=True)

    class Meta:
        model = SlackMessage
        fields = [
            'id',
            'slack_user_id',
            'slack_user_name',
            'message_text',
            'message_ts',
            'thread_ts',
            'raw_json',
            'channel_name',
            'workspace_name',
            'created_at',
        ]
        read_only_fields = ['id', 'created_at']


class SlackMessageListSerializer(serializers.ModelSerializer):
    """Lightweight serializer for listing messages (excludes raw_json for performance)."""

    channel_name = serializers.CharField(source='channel.channel_name', read_only=True)

    class Meta:
        model = SlackMessage
        fields = [
            'id',
            'slack_user_id',
            'slack_user_name',
            'message_text',
            'message_ts',
            'thread_ts',
            'channel_name',
            'created_at',
        ]
        read_only_fields = ['id', 'created_at']


class ProjectSlackChannelSerializer(serializers.ModelSerializer):
    """Serializer for ProjectSlackChannel model."""

    project_id = serializers.IntegerField(source='project.id', read_only=True)
    project_name = serializers.CharField(source='project.name', read_only=True)
    channel_id = serializers.CharField(source='slack_channel.channel_id', read_only=True)
    channel_name = serializers.CharField(source='slack_channel.channel_name', read_only=True)
    workspace_id = serializers.CharField(source='slack_channel.account.workspace_id', read_only=True)
    workspace_name = serializers.CharField(source='slack_channel.account.workspace_name', read_only=True)

    class Meta:
        model = ProjectSlackChannel
        fields = [
            'id',
            'project_id',
            'project_name',
            'channel_id',
            'channel_name',
            'workspace_id',
            'workspace_name',
            'created_at',
            'updated_at',
        ]
        read_only_fields = ['id', 'created_at', 'updated_at']


class ConnectChannelToProjectSerializer(serializers.Serializer):
    """Serializer for connecting a Slack channel to a project."""

    project_id = serializers.IntegerField(required=True)
    channel_id = serializers.CharField(required=True, help_text="Slack channel ID")
    workspace_id = serializers.CharField(required=True, help_text="Slack workspace ID")


class SlackAccountWithAuthSerializer(serializers.ModelSerializer):
    """Serializer for SlackAccount with authorization URL."""

    authorization_url = serializers.SerializerMethodField()

    class Meta:
        model = SlackAccount
        fields = [
            'id',
            'workspace_id',
            'workspace_name',
            'team_name',
            'bot_user_id',
            'created_at',
            'updated_at',
            'authorization_url',
        ]
        read_only_fields = ['id', 'created_at', 'updated_at', 'authorization_url']

    def get_authorization_url(self, obj):
        """Generate authorization URL for adding new workspace."""
        from integration.services import SlackOAuthService
        from django.conf import settings
        import jwt
        import time

        request = self.context.get('request')
        project_id = self.context.get('project_id')

        if not request or not request.user:
            return None

        # Create JWT state with user_id and project_id
        payload = {
            "user_id": request.user.id,
            "exp": int(time.time()) + 300  # 5 minutes expiry
        }

        if project_id:
            payload["project_id"] = project_id

        secret_key = getattr(settings, 'SECRET_KEY', 'default-secret')
        state = jwt.encode(payload, secret_key, algorithm="HS256")

        return SlackOAuthService.get_authorization_url(state=state)
