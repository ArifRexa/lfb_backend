"""
WebSocket routing for AI agent consumers.

This module defines WebSocket URL patterns for all AI agent WebSocket consumers.

Connection Flow for Business Assistant:
=======================================
1. New Session:
   - Frontend connects to: ws://host/ws/ai/assistant/
   - Backend generates session_id and sends: {"type": "session_created", "session_id": "uuid"}
   - Frontend stores session_id for future connections

2. Existing Session:
   - Frontend connects to: ws://host/ws/ai/assistant/{session_id}/
   - Backend loads existing session and sends message history

3. Message Flow:
   - Frontend sends: {"type": "message", "content": "user message"}
   - Backend processes and streams responses
   - Each response includes: {"type": "message", "role": "assistant", "content": "..."}
"""

from django.urls import re_path

from ai_agents.consumers.business_assistant_consumer import BusinessAssistantConsumer
from ai_agents.consumers.professional_chatbot_consumer import (
    ProfessionalChatbotConsumer,
)

websocket_urlpatterns = [
    # Project creation chatbot (existing)
    re_path(
        r"ws/ai/chatbot/(?P<session_id>[^/]+)/$",
        ProfessionalChatbotConsumer.as_asgi(),
        name="chatbot",
    ),
    # Business automation assistant - new session (no session_id)
    re_path(
        r"ws/ai/assistant/$",
        BusinessAssistantConsumer.as_asgi(),
        name="business_assistant_new",
    ),
    # Business automation assistant - existing session (with session_id)
    re_path(
        r"ws/ai/assistant/(?P<session_id>[^/]+)/$",
        BusinessAssistantConsumer.as_asgi(),
        name="business_assistant",
    ),
]
