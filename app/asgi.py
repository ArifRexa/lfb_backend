"""
ASGI config for app project.

It exposes the ASGI callable as a module-level variable named ``application``.

For more information on this file, see
https://docs.djangoproject.com/en/4.2/howto/deployment/asgi/
"""

import os
from django.core.asgi import get_asgi_application
from channels.routing import ProtocolTypeRouter, URLRouter
from channels.auth import AuthMiddlewareStack


os.environ.setdefault("DJANGO_SETTINGS_MODULE", "app.settings")

# application = get_asgi_application()


import notification.routing
import ai_agents.routing
import project.routing
from notification.middleware import JWTAuthMiddleware

# Combine WebSocket URL patterns from all apps
websocket_urlpatterns = (
    notification.routing.websocket_urlpatterns
    + ai_agents.routing.websocket_urlpatterns
    + project.routing.websocket_urlpatterns
)

application = ProtocolTypeRouter(
    {
        "http": get_asgi_application(),
        "websocket": JWTAuthMiddleware(
            AuthMiddlewareStack(URLRouter(websocket_urlpatterns))
        ),
    }
)
