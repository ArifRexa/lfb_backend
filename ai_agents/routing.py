"""
WebSocket routing for AI agent consumers.

This module defines WebSocket URL patterns for all AI agent WebSocket consumers.
"""

from django.urls import re_path
from ai_agents.consumers.professional_chatbot_consumer import ProfessionalChatbotConsumer
from ai_agents.consumers.business_assistant_consumer import BusinessAssistantConsumer

websocket_urlpatterns = [
    # Project creation chatbot (existing)
    re_path(
        r"ws/ai/chatbot/(?P<session_id>[^/]+)/$",
        ProfessionalChatbotConsumer.as_asgi(),
        name="chatbot",
    ),
    # Business automation assistant (new)
    re_path(
        r"ws/ai/assistant/(?P<session_id>[^/]+)/$",
        BusinessAssistantConsumer.as_asgi(),
        name="business_assistant",
    ),
]
