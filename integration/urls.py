"""
URL configuration for integration app.
"""

from django.urls import path
from rest_framework.routers import DefaultRouter
from rest_framework.permissions import AllowAny
from integration.views import (
    FirefliesViewSet,
    GmailViewSet,
    MeetingAttachmentViewSet,
    SlackViewSet,
)
app_name = "integration"

# Create router for ViewSets
router = DefaultRouter()

# ============================================================================
# Slack Endpoints
# ============================================================================
slack_urlpatterns = [
    # OAuth flow
    path(
        "slack/connect", SlackViewSet.as_view({"get": "connect"}), name="slack-connect"
    ),
    path(
        "slack/callback",
        SlackViewSet.as_view(
            {"get": "callback"},
            authentication_classes=[],
            permission_classes=[AllowAny],
        ),
        name="slack-callback",
    ),
    # Workspace management
    path(
        "slack/workspaces",
        SlackViewSet.as_view({"get": "workspaces"}),
        name="slack-workspaces",
    ),
    path(
        "slack/disconnect/<str:workspace_id>",
        SlackViewSet.as_view({"post": "disconnect"}),
        name="slack-disconnect",
    ),
    # Channel management
    path(
        "slack/channels/<str:workspace_id>",
        SlackViewSet.as_view({"get": "channels"}),
        name="slack-channels",
    ),
    # Project-Channel linking
    path(
        "slack/connect-channel-to-project",
        SlackViewSet.as_view({"post": "connect_channel_to_project"}),
        name="slack-connect-channel-to-project",
    ),
    path(
        "slack/project-channel/<str:project_id>",
        SlackViewSet.as_view({"get": "get_project_channel"}),
        name="slack-get-project-channel",
    ),
    path(
        "slack/disconnect-project-channel/<str:project_id>",
        SlackViewSet.as_view({"delete": "disconnect_project_channel"}),
        name="slack-disconnect-project-channel",
    ),
    # Message access
    path(
        "slack/messages/<str:channel_id>",
        SlackViewSet.as_view({"get": "messages"}),
        name="slack-messages",
    ),
    path(
        "slack/messages/fetch/<str:channel_id>",
        SlackViewSet.as_view({"post": "fetch_messages"}),
        name="slack-fetch-messages",
    ),
]

# ============================================================================
# Gmail Endpoints
# ============================================================================
gmail_urlpatterns = [
    # OAuth flow
    path(
        "gmail/connect", GmailViewSet.as_view({"get": "connect"}), name="gmail-connect"
    ),
    path(
        "gmail/callback",
        GmailViewSet.as_view(
            {"get": "callback"},
            authentication_classes=[],
            permission_classes=[AllowAny],
        ),
        name="gmail-callback",
    ),
    # Account management
    path(
        "gmail/accounts",
        GmailViewSet.as_view({"get": "accounts"}),
        name="gmail-accounts",
    ),
    path(
        "gmail/disconnect/<str:email_address>",
        GmailViewSet.as_view({"post": "disconnect"}),
        name="gmail-disconnect",
    ),
    # Sender management
    path(
        "gmail/connected/senders/<str:project_id>",
        GmailViewSet.as_view({"get": "senders"}),
        name="gmail-senders",
    ),
    # Email access
    path(
        "gmail/emails/<str:project_id>",
        GmailViewSet.as_view({"get": "emails"}),
        name="gmail-emails",
    ),
    path(
        "gmail/email/<str:email_id>",
        GmailViewSet.as_view({"get": "email_detail"}),
        name="gmail-email-detail",
    ),
    path(
        "gmail/reprocess-email/<str:email_id>",
        GmailViewSet.as_view({"post": "reprocess_email"}),
        name="gmail-reprocess-email",
    ),
    # Email threads
    path(
        "gmail/threads", GmailViewSet.as_view({"get": "threads"}), name="gmail-threads"
    ),
    path(
        "gmail/threads/<str:thread_id>",
        GmailViewSet.as_view({"get": "thread_detail"}),
        name="gmail-thread-detail",
    ),
    path(
        "gmail/threads/<str:thread_id>/link",
        GmailViewSet.as_view({"post": "link_thread"}),
        name="gmail-thread-link",
    ),
    # Sender mappings
    path(
        "gmail/sender-mappings",
        GmailViewSet.as_view({"get": "sender_mappings"}),
        name="gmail-sender-mappings",
    ),
    path(
        "gmail/sender-mappings/create",
        GmailViewSet.as_view({"post": "create_sender_mapping"}),
        name="gmail-sender-mapping-create",
    ),
    path(
        "gmail/sender-mappings/<str:mapping_id>",
        GmailViewSet.as_view({"delete": "delete_sender_mapping"}),
        name="gmail-sender-mapping-delete",
    ),
    # Pub/Sub webhook (no auth - Google sends push notifications here)
    path(
        "gmail/pubsub/webhook/",
        GmailViewSet.as_view(
            {"post": "pubsub_webhook"},
            authentication_classes=[],
            permission_classes=[AllowAny],
        ),
        name="gmail-pubsub-webhook",
    ),
    # Billing
    path(
        "gmail/billing-emails",
        GmailViewSet.as_view({"get": "billing_emails"}),
        name="gmail-billing-emails",
    ),
    path(
        "gmail/process-billing-emails",
        GmailViewSet.as_view({"post": "trigger_billing_processing"}),
        name="gmail-trigger-billing",
    ),
    path(
        "gmail/reprocess-billing-email/<str:billing_email_id>",
        GmailViewSet.as_view({"post": "reprocess_billing_email"}),
        name="gmail-reprocess-billing",
    ),
    # Service account
    path(
        "gmail/service-account/status",
        GmailViewSet.as_view({"get": "service_account_status"}),
        name="gmail-service-account-status",
    ),
    path(
        "gmail/service-account/setup-watch",
        GmailViewSet.as_view({"post": "service_account_setup_watch"}),
        name="gmail-service-account-setup-watch",
    ),
]

# ============================================================================
# Fireflies Endpoints
# ============================================================================
fireflies_urlpatterns = [
    # Webhook (no auth - Fireflies sends push notifications here)
    path(
        "fireflies/webhook/",
        FirefliesViewSet.as_view(
            {"post": "webhook"},
            authentication_classes=[],
            permission_classes=[AllowAny],
        ),
        name="fireflies-webhook",
    ),
    # Meeting management
    path(
        "fireflies/meetings/",
        FirefliesViewSet.as_view({"get": "list_meetings"}),
        name="fireflies-meetings",
    ),
    path(
        "fireflies/meetings/<str:meeting_id>/",
        FirefliesViewSet.as_view({"get": "meeting_detail"}),
        name="fireflies-meeting-detail",
    ),
    # Intake resolution
    path(
        "fireflies/meetings/<str:meeting_id>/resolve-intake",
        FirefliesViewSet.as_view({"post": "resolve_intake"}),
        name="fireflies-resolve-intake",
    ),
    path(
        "fireflies/meetings/<str:meeting_id>/prospect-opportunity/",
        FirefliesViewSet.as_view({"post": "prospect_opportunity"}),
        name="fireflies-prospect-opportunity",
    ),
    # Reprocess
    path(
        "fireflies/meetings/<str:meeting_id>/reprocess",
        FirefliesViewSet.as_view({"post": "reprocess_meeting"}),
        name="fireflies-reprocess",
    ),
    # Meeting attachments (visual/document context for extraction review)
    path(
        "fireflies/meetings/<str:meeting_id>/attachments/",
        MeetingAttachmentViewSet.as_view({"get": "list", "post": "create"}),
        name="fireflies-meeting-attachments",
    ),
    path(
        "fireflies/meetings/<str:meeting_id>/attachments/<int:pk>/",
        MeetingAttachmentViewSet.as_view({"delete": "destroy"}),
        name="fireflies-meeting-attachment-detail",
    ),
]

# Combine all URL patterns
urlpatterns = (
    slack_urlpatterns + gmail_urlpatterns + fireflies_urlpatterns + router.urls
)
