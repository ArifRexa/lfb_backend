"""
Serializers for Gmail integration models.
"""
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers
from integration.models import (
    GmailAccount,
    GmailEmail,
    EmailThread,
    SenderClientMapping,
    SenderProjectMapping,
    ServiceAccountConfig,
)


class GmailAccountSerializer(serializers.ModelSerializer):
    """Serializer for GmailAccount model."""

    class Meta:
        model = GmailAccount
        fields = [
            'id',
            'email_address',
            'is_watching',
            'is_service_account',
            'token_expiry',
            'watch_expiration',
            'created_at',
            'updated_at',
        ]
        read_only_fields = ['id', 'created_at', 'updated_at']


class GmailEmailListSerializer(serializers.ModelSerializer):
    """Lightweight serializer for listing emails (excludes body_html and raw_headers for performance)."""

    project_name = serializers.SerializerMethodField()
    body_preview = serializers.SerializerMethodField()

    class Meta:
        model = GmailEmail
        fields = [
            'id',
            'sender_email',
            'sender_name',
            'subject',
            'body_preview',
            'received_at',
            'processing_status',
            'is_processed_by_ai',
            'attachments_count',
            'project_name',
            'created_at',
        ]
        read_only_fields = ['id', 'created_at']

    def get_project_name(self, obj) -> str | None:
        """Get project name if email is linked to a project."""
        if obj.project:
            return obj.project.name
        return None

    def get_body_preview(self, obj) -> str:
        """Get preview of email body (first 200 characters)."""
        return obj.get_body_preview(max_length=200)


class GmailEmailDetailSerializer(serializers.ModelSerializer):
    """Full serializer for email details (includes all fields)."""

    project_id = serializers.SerializerMethodField()
    project_name = serializers.SerializerMethodField()
    gmail_account_email = serializers.EmailField(source='gmail_account.email_address', read_only=True)

    class Meta:
        model = GmailEmail
        fields = [
            'id',
            'gmail_account_email',
            'sender_email',
            'sender_name',
            'subject',
            'body_text',
            'body_html',
            'message_id',
            'thread_id',
            'received_at',
            'gmail_labels',
            'raw_headers',
            'attachments_count',
            'processing_status',
            'is_processed_by_ai',
            'ai_processing_result',
            'project_id',
            'project_name',
            'created_at',
            'updated_at',
        ]
        read_only_fields = ['id', 'created_at', 'updated_at']

    def get_project_id(self, obj) -> int | None:
        """Get project ID if email is linked to a project."""
        return obj.project_id

    def get_project_name(self, obj) -> str | None:
        """Get project name if email is linked to a project."""
        if obj.project:
            return obj.project.name
        return None


class GmailAccountWithAuthSerializer(serializers.ModelSerializer):
    """Serializer for GmailAccount with authorization URL."""

    authorization_url = serializers.SerializerMethodField()

    class Meta:
        model = GmailAccount
        fields = [
            'id',
            'email_address',
            'is_watching',
            'token_expiry',
            'watch_expiration',
            'created_at',
            'updated_at',
            'authorization_url',
        ]
        read_only_fields = ['id', 'created_at', 'updated_at', 'authorization_url']

    def get_authorization_url(self, obj):
        """Generate authorization URL for adding new Gmail account."""
        from integration.services import GmailOAuthService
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

        return GmailOAuthService.get_authorization_url(state=state)


# ============================================================================
# Email Thread Serializers
# ============================================================================


class EmailThreadListSerializer(serializers.ModelSerializer):
    """Lightweight serializer for listing email threads."""

    client_name = serializers.SerializerMethodField()
    project_name = serializers.SerializerMethodField()

    class Meta:
        model = EmailThread
        fields = [
            'id',
            'gmail_thread_id',
            'subject',
            'message_count',
            'last_message_at',
            'client',
            'client_name',
            'project',
            'project_name',
            'auto_linked',
            'participants',
            'created_at',
        ]
        read_only_fields = ['id', 'created_at']

    def get_client_name(self, obj) -> str | None:
        return obj.client.name if obj.client else None

    def get_project_name(self, obj) -> str | None:
        return obj.project.name if obj.project else None


class EmailThreadDetailSerializer(serializers.ModelSerializer):
    """Full serializer for email thread with nested emails."""

    client_name = serializers.SerializerMethodField()
    project_name = serializers.SerializerMethodField()
    linked_by_email = serializers.SerializerMethodField()
    emails = serializers.SerializerMethodField()

    class Meta:
        model = EmailThread
        fields = [
            'id',
            'gmail_thread_id',
            'subject',
            'message_count',
            'last_message_at',
            'client',
            'client_name',
            'project',
            'project_name',
            'auto_linked',
            'linked_by',
            'linked_by_email',
            'participants',
            'emails',
            'created_at',
            'updated_at',
        ]
        read_only_fields = ['id', 'created_at', 'updated_at']

    def get_client_name(self, obj) -> str | None:
        return obj.client.name if obj.client else None

    def get_project_name(self, obj) -> str | None:
        return obj.project.name if obj.project else None

    def get_linked_by_email(self, obj) -> str | None:
        return obj.linked_by.email if obj.linked_by else None

    @extend_schema_field(serializers.ListField(child=serializers.DictField()))
    def get_emails(self, obj) -> list[dict]:
        emails = obj.emails.filter(is_active=True).order_by('received_at')
        return [
            {
                'id': e.id,
                'sender_email': e.sender_email,
                'sender_name': e.sender_name,
                'subject': e.subject,
                'body_preview': (e.body_text or '')[:300],
                'received_at': e.received_at.isoformat() if e.received_at else None,
                'attachments_count': e.attachments_count,
            }
            for e in emails
        ]


class LinkThreadSerializer(serializers.Serializer):
    """Serializer for linking a thread to a client/project."""

    client_id = serializers.IntegerField(required=False, allow_null=True)
    project_id = serializers.IntegerField(required=False, allow_null=True)


# ============================================================================
# Sender Mapping Serializers
# ============================================================================


class SenderClientMappingSerializer(serializers.ModelSerializer):
    """Serializer for SenderClientMapping."""

    client_name = serializers.SerializerMethodField()
    mapped_by_email = serializers.SerializerMethodField()

    class Meta:
        model = SenderClientMapping
        fields = [
            'id',
            'sender_email',
            'client',
            'client_name',
            'is_auto_mapped',
            'mapped_by',
            'mapped_by_email',
            'created_at',
        ]
        read_only_fields = ['id', 'created_at']

    def get_client_name(self, obj) -> str | None:
        return obj.client.name if obj.client else None

    def get_mapped_by_email(self, obj) -> str | None:
        return obj.mapped_by.email if obj.mapped_by else None


class SenderProjectMappingSerializer(serializers.ModelSerializer):
    """Serializer for SenderProjectMapping."""

    project_name = serializers.SerializerMethodField()
    mapped_by_email = serializers.SerializerMethodField()

    class Meta:
        model = SenderProjectMapping
        fields = [
            'id',
            'sender_email',
            'project',
            'project_name',
            'mapped_by',
            'mapped_by_email',
            'created_at',
        ]
        read_only_fields = ['id', 'created_at']

    def get_project_name(self, obj) -> str | None:
        return obj.project.name if obj.project else None

    def get_mapped_by_email(self, obj) -> str | None:
        return obj.mapped_by.email if obj.mapped_by else None


class CreateSenderMappingSerializer(serializers.Serializer):
    """Serializer for creating a sender mapping (client or project)."""

    sender_email = serializers.EmailField(required=True)
    client_id = serializers.IntegerField(required=False, allow_null=True)
    project_id = serializers.IntegerField(required=False, allow_null=True)
    gmail_account_id = serializers.IntegerField(
        required=False,
        allow_null=True,
        help_text="ID of the GmailAccount (service or OAuth) to use for historical email backfill",
    )

    def validate(self, data):
        if not data.get('client_id') and not data.get('project_id'):
            raise serializers.ValidationError(
                "At least one of client_id or project_id is required."
            )
        return data


# ============================================================================
# Service Account Serializers
# ============================================================================


class ServiceAccountStatusSerializer(serializers.ModelSerializer):
    """Serializer for service account status (read-only, no credentials)."""

    class Meta:
        model = ServiceAccountConfig
        fields = [
            'id',
            'service_account_email',
            'delegated_user_email',
            'is_active',
            'is_watching',
            'watch_expiration',
            'history_id',
            'scopes',
            'created_at',
            'updated_at',
        ]
        read_only_fields = fields
