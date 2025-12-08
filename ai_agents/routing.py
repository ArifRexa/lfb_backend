"""
WebSocket routing for AI agent consumers.

This module defines WebSocket URL patterns for all AI agent WebSocket consumers.
"""

from django.urls import re_path
from ai_agents.consumers.professional_chatbot_consumer import ProfessionalChatbotConsumer

websocket_urlpatterns = [
    re_path(
        r"ws/ai/chatbot/(?P<session_id>[^/]+)/$",
        ProfessionalChatbotConsumer.as_asgi(),
        name="chatbot",
    ),
]
