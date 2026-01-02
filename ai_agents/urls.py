"""
AI Agents URL Configuration

Routes for chat session management.
"""
from django.urls import path
from rest_framework.routers import DefaultRouter

from ai_agents.views import ChatSessionViewSet


app_name = "ai_agents"

router = DefaultRouter()

# Chat session management endpoints
router.register("chat-sessions", ChatSessionViewSet, basename="chat-session")

urlpatterns = router.urls
