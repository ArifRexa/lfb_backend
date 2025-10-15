"""
URL configuration for integration app.
"""
from django.urls import path
from rest_framework.routers import DefaultRouter
from rest_framework.permissions import AllowAny
from integration.views import SlackViewSet

app_name = 'integration'

# Create router for ViewSets
router = DefaultRouter()

# Slack endpoints
# All routes will be under /api/v1/integration/slack/
urlpatterns = [
    # OAuth flow
    path('slack/connect', SlackViewSet.as_view({'get': 'connect'}), name='slack-connect'),
    path('slack/callback', SlackViewSet.as_view(
        {'get': 'callback'},
        authentication_classes=[],
        permission_classes=[AllowAny]
    ), name='slack-callback'),

    # Workspace management
    path('slack/workspaces', SlackViewSet.as_view({'get': 'workspaces'}), name='slack-workspaces'),
    path('slack/disconnect/<str:workspace_id>', SlackViewSet.as_view({'post': 'disconnect'}), name='slack-disconnect'),

    # Channel management
    path('slack/channels/<str:workspace_id>', SlackViewSet.as_view({'get': 'channels'}), name='slack-channels'),
    # path('slack/channels/select', SlackViewSet.as_view({'post': 'select_channels'}), name='slack-select-channels'),
    # path('slack/channels/sync/<str:workspace_id>', SlackViewSet.as_view({'post': 'sync_channels'}), name='slack-sync-channels'),

    # Project-Channel linking
    path('slack/connect-channel-to-project', SlackViewSet.as_view({'post': 'connect_channel_to_project'}), name='slack-connect-channel-to-project'),
    path('slack/project-channel/<str:project_id>', SlackViewSet.as_view({'get': 'get_project_channel'}), name='slack-get-project-channel'),
    path('slack/disconnect-project-channel/<str:project_id>', SlackViewSet.as_view({'delete': 'disconnect_project_channel'}), name='slack-disconnect-project-channel'),

    # Message access
    path('slack/messages/<str:channel_id>', SlackViewSet.as_view({'get': 'messages'}), name='slack-messages'),
    path('slack/messages/fetch/<str:channel_id>', SlackViewSet.as_view({'post': 'fetch_messages'}), name='slack-fetch-messages'),
]

urlpatterns += router.urls
