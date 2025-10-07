from urllib.parse import parse_qs
from channels.db import database_sync_to_async
from django.contrib.auth import get_user_model
from rest_framework_simplejwt.tokens import UntypedToken
from rest_framework_simplejwt.exceptions import InvalidToken, TokenError
from django.contrib.auth.models import AnonymousUser


User = get_user_model()


@database_sync_to_async
def get_user_from_token(token):
    try:
        UntypedToken(token)  # validates
        from rest_framework_simplejwt.authentication import JWTAuthentication

        validated_token = JWTAuthentication().get_validated_token(token)
        user = JWTAuthentication().get_user(validated_token)
        return user
    except (InvalidToken, TokenError, User.DoesNotExist):
        print("Invalid token or user does not exist")
        return AnonymousUser()


class JWTAuthMiddleware:
    """
    Extracts ?token=JWT from WebSocket connection
    and authenticates user.
    """

    def __init__(self, app):
        # Store the ASGI application we were passed
        self.app = app

    async def __call__(self, scope, receive, send):
        qs = scope["query_string"].decode("utf-8")
        token = parse_qs(qs).get("jwt", [None])[0]  # token is a list with one
        if not token:
            raise ValueError("No token provided")
        scope["user"] = await get_user_from_token(token)
        return await self.app(scope, receive, send)
