"""
AI Agents URL Configuration

Routes for chat session management.
"""
from django.urls import path
from rest_framework.routers import DefaultRouter

from ai_agents.views import (
    BadgeViewSet,
    BusinessSessionViewSet,
    ChatSessionViewSet,
    ClientChipsView,
    SessionSystemMessageView,
)


app_name = "ai_agents"

router = DefaultRouter()

# Chat session management endpoints
router.register("chat-sessions", ChatSessionViewSet, basename="chat-session")

# Business assistant session endpoints
router.register("business-sessions", BusinessSessionViewSet, basename="business-session")

# Badge system endpoints
router.register("badges", BadgeViewSet, basename="badge")

urlpatterns = router.urls + [
    # Client portal Bravo chip suggestions
    path("chips/", ClientChipsView.as_view(), name="client-chips"),
    # Drawer bridge — frontend posts drawer actions into the Bravo thread
    path(
        "sessions/<str:session_id>/system-message/",
        SessionSystemMessageView.as_view(),
        name="session-system-message",
    ),
]
