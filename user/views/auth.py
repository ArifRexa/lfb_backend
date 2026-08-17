from urllib.parse import urlparse

from rest_framework import decorators, exceptions, response
from rest_framework.viewsets import GenericViewSet

from user.serializers.auth import (
    EmailTokenSerializer,
    ResetPasswordSerializer,
    SendResetPasswordEmailSerializer,
)


class DevAuthTokenViewSet(GenericViewSet):
    """
    This view is used to get the email token for the development environment.
    It is used to get the email token for the development environment.
    """

    ALLOWED_ORIGINS = {
        "lfb-staging-api.new901.io",
        "lfb.new901.io",
        "localhost",
        "127.0.0.1",
        "jtunnel.new901.io",
    }
    permission_classes = []
    authentication_classes = []
    serializer_class = EmailTokenSerializer

    def _get_request_origin_host(self, request) -> str | None:
        origin = request.META.get("HTTP_ORIGIN") or request.META.get("HTTP_REFERER")
        if not origin:
            return None
        parsed = urlparse(origin)
        if not parsed.hostname:
            return None
        return parsed.hostname.lower()

    def _ensure_allowed_origin(self, request):
        host = self._get_request_origin_host(request)
        if not host or host not in self.ALLOWED_ORIGINS:
            raise exceptions.PermissionDenied(
                "Requests from this origin are not allowed."
            )

    @decorators.action(
        methods=["post"],
        detail=False,
        url_path="email",
        url_name="email",
    )
    def email(self, request):
        self._ensure_allowed_origin(request)
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        return response.Response(serializer.save())


class AuthViewSet(GenericViewSet):
    @decorators.action(
        methods=["post"],
        detail=False,
        url_path="send-reset-password-email",
        url_name="send-reset-password-email",
        serializer_class=SendResetPasswordEmailSerializer,
        permission_classes=[],
        authentication_classes=[],
    )
    def send_reset_password_email(self, request):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return response.Response(
            {
                "message": "If an account exists with this email, a password reset link has been sent."
            }
        )

    @decorators.action(
        methods=["post"],
        detail=False,
        url_path="reset-password",
        url_name="reset-password",
        serializer_class=ResetPasswordSerializer,
        permission_classes=[],
        authentication_classes=[],
    )
    def reset_password(self, request):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return response.Response({"message": "Password reset successfully."})
