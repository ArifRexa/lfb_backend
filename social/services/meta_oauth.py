"""Meta (Facebook + Instagram) OAuth + account discovery service.

OAuth flow:
    1. Frontend hits `/api/social/social_accounts/connect/?provider=meta&client_id=X`.
       The view calls `MetaOAuthService.get_authorization_url(state)` and returns
       the URL. State is a signed JWT carrying client_id + initiating user id.
    2. User authorizes on Facebook. Facebook redirects to our
       `META_REDIRECT_URI` with ?code=...&state=...
    3. The callback view calls `exchange_code_for_token(code)` which returns a
       short-lived user access token. We immediately swap it for a long-lived
       (~60 day) token via `exchange_for_long_lived_token(...)`.
    4. We persist a `MetaAccount`, then fetch and persist all FB Pages the
       user authorized via `sync_pages(account)`. For each page we derive a
       page-scoped access token (effectively never-expiring while the user
       token is alive) and detect the linked Instagram Business account.
    5. The client / staff later picks one page via `select_page` to create a
       `ClientSocialAccount` link for publishing.

Token storage:
    All tokens are Fernet-encrypted via `social.utils.encryption.encrypt_token`
    before being written. Callers never see plaintext; use the corresponding
    `decrypt_token` helper when invoking Graph API.
"""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import Any
from urllib.parse import urlencode

import httpx
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from social.models import MetaAccount, MetaPage
from social.utils.encryption import encrypt_token

logger = logging.getLogger(__name__)


class MetaOAuthError(Exception):
    """Raised when the Meta OAuth or Graph API returns an error response."""


class MetaOAuthService:
    """OAuth + page discovery for the Meta Graph API."""

    AUTHORIZE_URL = "https://www.facebook.com/{version}/dialog/oauth"
    GRAPH_BASE_URL = "https://graph.facebook.com/{version}"

    @classmethod
    def _version(cls) -> str:
        return getattr(settings, "META_GRAPH_API_VERSION", "v21.0")

    @classmethod
    def _graph_url(cls, path: str) -> str:
        base = cls.GRAPH_BASE_URL.format(version=cls._version())
        return f"{base}/{path.lstrip('/')}"

    @classmethod
    def get_authorization_url(cls, state: str) -> str:
        """Build the Facebook OAuth dialog URL.
        Args:
            state: A signed JWT carrying client_id + initiating user id.
        """
        if not settings.META_APP_ID or not settings.META_REDIRECT_URI:
            raise MetaOAuthError("META_APP_ID / META_REDIRECT_URI not configured.")

        params = {
            "client_id": settings.META_APP_ID,
            "redirect_uri": settings.META_REDIRECT_URI,
            "state": state,
            "response_type": "code",
            "scope": ",".join(settings.META_OAUTH_SCOPES),
        }
        url = cls.AUTHORIZE_URL.format(version=cls._version())
        return f"{url}?{urlencode(params)}"

    # ------------------------------------------------------------------
    # Token exchange
    # ------------------------------------------------------------------

    @classmethod
    def exchange_code_for_token(cls, code: str) -> dict[str, Any]:
        """Trade the OAuth `code` for a short-lived user access token."""
        params = {
            "client_id": settings.META_APP_ID,
            "client_secret": settings.META_APP_SECRET,
            "redirect_uri": settings.META_REDIRECT_URI,
            "code": code,
        }
        with httpx.Client(timeout=30.0) as client:
            resp = client.get(cls._graph_url("oauth/access_token"), params=params)
        return cls._raise_or_json(resp, "exchange_code_for_token")

    @classmethod
    def exchange_for_long_lived_token(cls, short_lived_token: str) -> dict[str, Any]:
        """Swap a short-lived user token for a ~60 day long-lived token."""
        params = {
            "grant_type": "fb_exchange_token",
            "client_id": settings.META_APP_ID,
            "client_secret": settings.META_APP_SECRET,
            "fb_exchange_token": short_lived_token,
        }
        with httpx.Client(timeout=30.0) as client:
            resp = client.get(cls._graph_url("oauth/access_token"), params=params)
        return cls._raise_or_json(resp, "exchange_for_long_lived_token")

    # ------------------------------------------------------------------
    # Account + page discovery
    # ------------------------------------------------------------------

    @classmethod
    def fetch_me(cls, user_access_token: str) -> dict[str, Any]:
        params = {"fields": "id,name", "access_token": user_access_token}
        with httpx.Client(timeout=30.0) as client:
            resp = client.get(cls._graph_url("me"), params=params)
        return cls._raise_or_json(resp, "fetch_me")

    @classmethod
    def fetch_pages(cls, user_access_token: str) -> list[dict[str, Any]]:
        """List all FB Pages the user granted access to.

        Page entries include `access_token` (the page-scoped token) and
        `instagram_business_account` when an IG business account is linked.
        """
        pages: list[dict[str, Any]] = []
        url = cls._graph_url("me/accounts")
        params = {
            "fields": (
                "id,name,category,access_token,instagram_business_account{id,username}"
            ),
            "access_token": user_access_token,
            "limit": 100,
        }
        with httpx.Client(timeout=30.0) as client:
            while url:
                resp = client.get(url, params=params)
                data = cls._raise_or_json(resp, "fetch_pages")
                pages.extend(data.get("data", []))
                next_url = (data.get("paging") or {}).get("next")
                if not next_url:
                    break
                # `next` already contains all params.
                url = next_url
                params = None
        return pages

    # ------------------------------------------------------------------
    # Persistence
    # ------------------------------------------------------------------

    @staticmethod
    @transaction.atomic
    def save_account(
        *,
        client,
        connected_by,
        meta_user: dict[str, Any],
        long_lived_token_data: dict[str, Any],
        granted_scopes: list[str] | None = None,
    ) -> MetaAccount:
        """Upsert a `MetaAccount` for (client, meta_user_id)."""
        token = long_lived_token_data.get("access_token")
        if not token:
            raise MetaOAuthError("Long-lived token response missing access_token.")

        expires_in = long_lived_token_data.get("expires_in")
        token_expires_at = (
            timezone.now() + timedelta(seconds=int(expires_in)) if expires_in else None
        )

        account, created = MetaAccount.objects.update_or_create(
            client=client,
            meta_user_id=meta_user["id"],
            defaults={
                "meta_user_name": meta_user.get("name", ""),
                "access_token": encrypt_token(token),
                "token_expires_at": token_expires_at,
                "scopes": granted_scopes or list(settings.META_OAUTH_SCOPES),
                "connected_by": connected_by,
                "last_synced_at": timezone.now(),
                "is_active": True,
            },
        )
        logger.info(
            "Meta account %s for client=%s user=%s",
            "created" if created else "updated",
            client.pk,
            meta_user.get("id"),
        )
        return account

    @staticmethod
    @transaction.atomic
    def sync_pages(
        account: MetaAccount, pages_payload: list[dict[str, Any]]
    ) -> list[MetaPage]:
        """Upsert MetaPage rows from the Graph API /me/accounts payload."""
        kept_ids: list[int] = []
        for raw in pages_payload:
            page_token = raw.get("access_token")
            if not page_token:
                logger.warning(
                    "Skipping page %s: no access_token returned.", raw.get("id")
                )
                continue

            ig = raw.get("instagram_business_account") or {}
            page, _ = MetaPage.objects.update_or_create(
                account=account,
                page_id=raw["id"],
                defaults={
                    "page_name": raw.get("name", ""),
                    "category": raw.get("category", "") or "",
                    "page_access_token": encrypt_token(page_token),
                    "instagram_business_account_id": ig.get("id", "") or "",
                    "instagram_username": ig.get("username", "") or "",
                    "is_active": True,
                },
            )
            kept_ids.append(page.pk)

        # Soft-deactivate pages the user revoked.
        account.pages.exclude(pk__in=kept_ids).update(is_active=False)

        return list(account.pages.filter(pk__in=kept_ids))

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    @staticmethod
    def _raise_or_json(resp: httpx.Response, op: str) -> dict[str, Any]:
        try:
            data = resp.json()
        except Exception as exc:
            logger.error("Meta %s: non-JSON response %s", op, resp.text[:300])
            raise MetaOAuthError(f"Meta {op}: non-JSON response") from exc

        if resp.status_code >= 400 or "error" in data:
            err = data.get("error", {}) if isinstance(data, dict) else {}
            msg = err.get("message") or str(data)[:300]
            logger.error("Meta %s failed: %s", op, msg)
            raise MetaOAuthError(f"Meta {op}: {msg}")
        return data
