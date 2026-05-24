"""Connect / list / disconnect APIs for client-owned social accounts.

Endpoints (mounted under `/api/social/social_accounts/`):

  GET    connect/?provider=meta|tiktok&client_id=X
         → { authorization_url, ... }  — frontend opens this URL.

  GET    meta/callback/?code=&state=
         → 302 redirect to SOCIAL_OAUTH_FRONTEND_REDIRECT with status params.
         Public (no auth) — the OAuth provider hits this.

  GET    tiktok/callback/?code=&state=
         → same pattern as Meta.

  GET    ?client_id=X
         → { meta: [...], tiktok: [...], links: [...] }

  GET    meta/{account_id}/pages/    → list pages on a connected Meta install,
         optionally re-syncing live from Graph (refresh=1).

  POST   select/
         body: { client_id, provider, meta_page_id | tiktok_account_id }
         → creates/updates the default ClientSocialAccount link.

  DELETE meta/{account_id}/         → soft-disconnect a Meta install.
  DELETE tiktok/{account_id}/       → soft-disconnect a TikTok install.
  DELETE links/{link_id}/           → unlink a chosen page/account.
"""

from __future__ import annotations

import logging
import time
from urllib.parse import urlencode

import jwt
from django.conf import settings
from django.db import transaction
from django.shortcuts import redirect
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import serializers as drf_serializers
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response

from social.constants import SocialProviderChoices
from social.models import (
    ClientSocialAccount,
    MetaAccount,
    MetaPage,
    TikTokAccount,
)
from social.serializers import (
    ClientSocialAccountSelectSerializer,
    ClientSocialAccountSerializer,
    MetaAccountSerializer,
    MetaPageSerializer,
    TikTokAccountSerializer,
)
from social.services.meta_oauth import MetaOAuthError, MetaOAuthService
from social.services.tiktok_oauth import TikTokOAuthError, TikTokOAuthService
from user.models import ClientUser, User

logger = logging.getLogger(__name__)

STATE_TTL_SECONDS = 30 * 60  # 30 minutes


def _encode_state(payload: dict) -> str:
    payload = {**payload, "exp": int(time.time()) + STATE_TTL_SECONDS}
    return jwt.encode(payload, settings.SECRET_KEY, algorithm="HS256")


def _decode_state(state: str) -> dict:
    return jwt.decode(state, settings.SECRET_KEY, algorithms=["HS256"])


def _frontend_redirect(**params) -> "redirect":
    base = settings.SOCIAL_OAUTH_FRONTEND_REDIRECT
    sep = "&" if "?" in base else "?"
    clean = {k: v for k, v in params.items() if v is not None}
    return redirect(f"{base}{sep}{urlencode(clean)}")


class SocialAccountsViewSet(viewsets.GenericViewSet):
    """Connect / list / disconnect FB, Instagram, and TikTok for a client."""

    permission_classes = [IsAuthenticated]
    serializer_class = drf_serializers.Serializer  # default; per-action override below

    # ------------------------------------------------------------------
    # Connect / list / disconnect
    # ------------------------------------------------------------------

    @extend_schema(
        parameters=[
            OpenApiParameter(
                name="provider",
                required=True,
                type=OpenApiTypes.STR,
                enum=["meta", "tiktok"],
                description="Which network the client is connecting.",
            ),
            OpenApiParameter(
                name="client_id",
                required=True,
                type=OpenApiTypes.INT,
                description="ClientUser id the connection will belong to.",
            ),
        ],
        responses={
            200: {
                "type": "object",
                "properties": {
                    "authorization_url": {"type": "string"},
                    "provider": {"type": "string"},
                    "client_id": {"type": "integer"},
                    "expires_in": {"type": "integer"},
                },
            }
        },
    )
    @action(detail=False, methods=["get"], url_path="connect")
    def connect(self, request):
        """Return an OAuth authorization URL for the given provider + client."""
        provider = (request.query_params.get("provider") or "").lower()
        client_id = request.query_params.get("client_id")

        if provider not in ("meta", "tiktok"):
            return Response(
                {"error": "provider must be 'meta' or 'tiktok'."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if not client_id:
            return Response(
                {"error": "client_id is required."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            client = ClientUser.objects.get(pk=int(client_id))
        except (ClientUser.DoesNotExist, ValueError, TypeError):
            return Response(
                {"error": "client_id not found."},
                status=status.HTTP_404_NOT_FOUND,
            )

        state = _encode_state(
            {
                "client_id": client.pk,
                "user_id": request.user.pk,
                "provider": provider,
            }
        )

        try:
            if provider == "meta":
                url = MetaOAuthService.get_authorization_url(state)
            else:
                url = TikTokOAuthService.get_authorization_url(state)
        except (MetaOAuthError, TikTokOAuthError) as exc:
            return Response({"error": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        return Response(
            {
                "authorization_url": url,
                "provider": provider,
                "client_id": client.pk,
                "expires_in": STATE_TTL_SECONDS,
            }
        )

    @extend_schema(
        parameters=[
            OpenApiParameter(
                name="client_id",
                required=False,
                type=OpenApiTypes.INT,
                description="Filter to a single client.",
            ),
        ],
        responses={
            200: {
                "type": "object",
                "properties": {
                    "meta": {"type": "array"},
                    "tiktok": {"type": "array"},
                    "links": {"type": "array"},
                },
            }
        },
    )
    def list(self, request):
        """List connected installations + active publishing links for a client."""
        client_id = request.query_params.get("client_id")
        meta_qs = MetaAccount.objects.filter(is_active=True)
        tiktok_qs = TikTokAccount.objects.filter(is_active=True)
        link_qs = ClientSocialAccount.objects.filter(is_active=True)

        if client_id:
            meta_qs = meta_qs.filter(client_id=client_id)
            tiktok_qs = tiktok_qs.filter(client_id=client_id)
            link_qs = link_qs.filter(client_id=client_id)

        meta_qs = meta_qs.prefetch_related("pages")
        link_qs = link_qs.select_related("meta_page", "tiktok_account")

        return Response(
            {
                "meta": MetaAccountSerializer(meta_qs, many=True).data,
                "tiktok": TikTokAccountSerializer(tiktok_qs, many=True).data,
                "links": ClientSocialAccountSerializer(link_qs, many=True).data,
            }
        )

    # ------------------------------------------------------------------
    # Meta — callback, pages, disconnect
    # ------------------------------------------------------------------

    @action(
        detail=False,
        methods=["get"],
        url_path="meta/callback",
        authentication_classes=[],
        permission_classes=[AllowAny],
    )
    def meta_callback(self, request):
        """OAuth callback for Meta. Persists tokens + pages, redirects FE."""
        code = request.query_params.get("code")
        state = request.query_params.get("state")
        error = request.query_params.get("error_description") or request.query_params.get("error")

        if error:
            return _frontend_redirect(
                provider="meta", status="error", message=error
            )
        if not code or not state:
            return _frontend_redirect(
                provider="meta",
                status="error",
                message="Missing code or state.",
            )

        try:
            payload = _decode_state(state)
        except jwt.ExpiredSignatureError:
            return _frontend_redirect(
                provider="meta", status="error", message="Authorization expired."
            )
        except jwt.InvalidTokenError:
            return _frontend_redirect(
                provider="meta", status="error", message="Invalid state token."
            )

        try:
            client = ClientUser.objects.get(pk=payload["client_id"])
            initiator = User.objects.filter(pk=payload.get("user_id")).first()
        except ClientUser.DoesNotExist:
            return _frontend_redirect(
                provider="meta", status="error", message="Client not found."
            )

        try:
            short = MetaOAuthService.exchange_code_for_token(code)
            long_lived = MetaOAuthService.exchange_for_long_lived_token(
                short["access_token"]
            )
            user_info = MetaOAuthService.fetch_me(long_lived["access_token"])
            with transaction.atomic():
                account = MetaOAuthService.save_account(
                    client=client,
                    connected_by=initiator,
                    meta_user=user_info,
                    long_lived_token_data=long_lived,
                )
                pages_payload = MetaOAuthService.fetch_pages(
                    long_lived["access_token"]
                )
                MetaOAuthService.sync_pages(account, pages_payload)
        except MetaOAuthError as exc:
            logger.exception("Meta OAuth callback failed")
            return _frontend_redirect(
                provider="meta", status="error", message=str(exc)
            )

        return _frontend_redirect(
            provider="meta",
            status="success",
            client_id=client.pk,
            account_id=account.pk,
            pages=account.pages.filter(is_active=True).count(),
        )

    @extend_schema(
        parameters=[
            OpenApiParameter(
                name="refresh",
                required=False,
                type=OpenApiTypes.BOOL,
                description="Re-sync pages live from Graph before returning.",
            )
        ],
        responses={200: MetaPageSerializer(many=True)},
    )
    @action(
        detail=False,
        methods=["get"],
        url_path=r"meta/(?P<account_id>\d+)/pages",
    )
    def meta_pages(self, request, account_id=None):
        """List pages on a connected Meta installation."""
        try:
            account = MetaAccount.objects.get(pk=account_id, is_active=True)
        except MetaAccount.DoesNotExist:
            return Response(
                {"error": "Meta account not found."},
                status=status.HTTP_404_NOT_FOUND,
            )

        if request.query_params.get("refresh") in ("1", "true", "True"):
            from social.utils.encryption import decrypt_token

            try:
                token = decrypt_token(account.access_token)
                payload = MetaOAuthService.fetch_pages(token)
                MetaOAuthService.sync_pages(account, payload)
            except MetaOAuthError as exc:
                return Response(
                    {"error": str(exc)}, status=status.HTTP_502_BAD_GATEWAY
                )

        pages = account.pages.filter(is_active=True)
        return Response(MetaPageSerializer(pages, many=True).data)

    @action(
        detail=False,
        methods=["delete"],
        url_path=r"meta/(?P<account_id>\d+)",
    )
    def meta_disconnect(self, request, account_id=None):
        """Soft-disconnect a Meta installation and its pages + links."""
        try:
            account = MetaAccount.objects.get(pk=account_id)
        except MetaAccount.DoesNotExist:
            return Response(
                {"error": "Meta account not found."},
                status=status.HTTP_404_NOT_FOUND,
            )

        with transaction.atomic():
            account.is_active = False
            account.save(update_fields=["is_active", "updated_at"])
            page_ids = list(account.pages.values_list("pk", flat=True))
            account.pages.update(is_active=False)
            ClientSocialAccount.objects.filter(meta_page_id__in=page_ids).update(
                is_active=False
            )

        return Response(
            {"message": "Meta account disconnected.", "account_id": account.pk}
        )

    # ------------------------------------------------------------------
    # TikTok — callback, disconnect
    # ------------------------------------------------------------------

    @action(
        detail=False,
        methods=["get"],
        url_path="tiktok/callback",
        authentication_classes=[],
        permission_classes=[AllowAny],
    )
    def tiktok_callback(self, request):
        code = request.query_params.get("code")
        state = request.query_params.get("state")
        error = request.query_params.get("error_description") or request.query_params.get("error")

        if error:
            return _frontend_redirect(
                provider="tiktok", status="error", message=error
            )
        if not code or not state:
            return _frontend_redirect(
                provider="tiktok",
                status="error",
                message="Missing code or state.",
            )

        try:
            payload = _decode_state(state)
        except jwt.ExpiredSignatureError:
            return _frontend_redirect(
                provider="tiktok", status="error", message="Authorization expired."
            )
        except jwt.InvalidTokenError:
            return _frontend_redirect(
                provider="tiktok", status="error", message="Invalid state token."
            )

        try:
            client = ClientUser.objects.get(pk=payload["client_id"])
            initiator = User.objects.filter(pk=payload.get("user_id")).first()
        except ClientUser.DoesNotExist:
            return _frontend_redirect(
                provider="tiktok", status="error", message="Client not found."
            )

        try:
            token_payload = TikTokOAuthService.exchange_code_for_token(code)
            user_info = TikTokOAuthService.fetch_user_info(
                token_payload["access_token"]
            )
            account = TikTokOAuthService.save_account(
                client=client,
                connected_by=initiator,
                token_payload=token_payload,
                user_info=user_info,
            )
        except TikTokOAuthError as exc:
            logger.exception("TikTok OAuth callback failed")
            return _frontend_redirect(
                provider="tiktok", status="error", message=str(exc)
            )

        return _frontend_redirect(
            provider="tiktok",
            status="success",
            client_id=client.pk,
            account_id=account.pk,
        )

    @action(
        detail=False,
        methods=["delete"],
        url_path=r"tiktok/(?P<account_id>\d+)",
    )
    def tiktok_disconnect(self, request, account_id=None):
        try:
            account = TikTokAccount.objects.get(pk=account_id)
        except TikTokAccount.DoesNotExist:
            return Response(
                {"error": "TikTok account not found."},
                status=status.HTTP_404_NOT_FOUND,
            )

        with transaction.atomic():
            account.is_active = False
            account.save(update_fields=["is_active", "updated_at"])
            ClientSocialAccount.objects.filter(tiktok_account=account).update(
                is_active=False
            )

        return Response(
            {"message": "TikTok account disconnected.", "account_id": account.pk}
        )

    # ------------------------------------------------------------------
    # ClientSocialAccount selection (which page/account to publish from)
    # ------------------------------------------------------------------

    @extend_schema(
        request=ClientSocialAccountSelectSerializer,
        responses={200: ClientSocialAccountSerializer},
    )
    @action(detail=False, methods=["post"], url_path="select")
    def select(self, request):
        """Pick the default page/account to publish under for (client, provider)."""
        serializer = ClientSocialAccountSelectSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        try:
            client = ClientUser.objects.get(pk=data["client_id"])
        except ClientUser.DoesNotExist:
            return Response(
                {"error": "client_id not found."},
                status=status.HTTP_404_NOT_FOUND,
            )

        provider = data["provider"]
        meta_page = None
        tiktok_account = None

        if provider in (
            SocialProviderChoices.FACEBOOK,
            SocialProviderChoices.INSTAGRAM,
        ):
            try:
                meta_page = MetaPage.objects.select_related("account").get(
                    pk=data["meta_page_id"],
                    is_active=True,
                    account__client=client,
                    account__is_active=True,
                )
            except MetaPage.DoesNotExist:
                return Response(
                    {"error": "meta_page_id not found for this client."},
                    status=status.HTTP_404_NOT_FOUND,
                )

            if (
                provider == SocialProviderChoices.INSTAGRAM
                and not meta_page.has_instagram
            ):
                return Response(
                    {
                        "error": (
                            "This Facebook page has no linked Instagram "
                            "business account. Link one in Meta Business "
                            "Suite, then re-sync."
                        )
                    },
                    status=status.HTTP_400_BAD_REQUEST,
                )
        else:  # tiktok
            try:
                tiktok_account = TikTokAccount.objects.get(
                    pk=data["tiktok_account_id"],
                    client=client,
                    is_active=True,
                )
            except TikTokAccount.DoesNotExist:
                return Response(
                    {"error": "tiktok_account_id not found for this client."},
                    status=status.HTTP_404_NOT_FOUND,
                )

        with transaction.atomic():
            # Demote prior defaults so the unique constraint holds.
            ClientSocialAccount.objects.filter(
                client=client,
                provider=provider,
                is_default=True,
                is_active=True,
            ).update(is_default=False)

            link, _ = ClientSocialAccount.objects.update_or_create(
                client=client,
                provider=provider,
                meta_page=meta_page,
                tiktok_account=tiktok_account,
                defaults={"is_default": True, "is_active": True},
            )

        return Response(
            ClientSocialAccountSerializer(link).data,
            status=status.HTTP_200_OK,
        )

    @action(
        detail=False,
        methods=["delete"],
        url_path=r"links/(?P<link_id>\d+)",
    )
    def unlink(self, request, link_id=None):
        """Soft-delete a ClientSocialAccount link (does not revoke OAuth)."""
        try:
            link = ClientSocialAccount.objects.get(pk=link_id)
        except ClientSocialAccount.DoesNotExist:
            return Response(
                {"error": "Link not found."},
                status=status.HTTP_404_NOT_FOUND,
            )
        link.is_active = False
        link.is_default = False
        link.save(update_fields=["is_active", "is_default", "updated_at"])
        return Response({"message": "Link removed.", "link_id": link.pk})
