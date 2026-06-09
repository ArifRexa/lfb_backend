"""TikTok OAuth + account info service.

Flow:
    1. View calls `TikTokOAuthService.get_authorization_url(state)` and returns
       the redirect URL.
    2. TikTok redirects to `TIKTOK_REDIRECT_URI` with ?code=... &state=...
    3. The callback view calls `exchange_code_for_token(code)` to get
       access + refresh tokens, then `fetch_user_info` for handle/avatar,
       then persists via `save_account(...)`.

Token lifetimes (as of v2 API): access_token ~24h, refresh_token ~365d sliding.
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

from social.models import TikTokAccount
from social.utils.encryption import encrypt_token

logger = logging.getLogger(__name__)


class TikTokOAuthError(Exception):
    pass


class TikTokOAuthService:
    """OAuth + user info for TikTok Login Kit / for-business v2."""

    AUTHORIZE_URL = "https://www.tiktok.com/v2/auth/authorize/"
    TOKEN_URL = "https://open.tiktokapis.com/v2/oauth/token/"
    REFRESH_URL = "https://open.tiktokapis.com/v2/oauth/token/"
    USER_INFO_URL = "https://open.tiktokapis.com/v2/user/info/"

    @classmethod
    def get_authorization_url(cls, state: str) -> str:
        if not settings.TIKTOK_CLIENT_KEY or not settings.TIKTOK_REDIRECT_URI:
            raise TikTokOAuthError(
                "TIKTOK_CLIENT_KEY / TIKTOK_REDIRECT_URI not configured."
            )

        params = {
            "client_key": settings.TIKTOK_CLIENT_KEY,
            "scope": ",".join(settings.TIKTOK_OAUTH_SCOPES),
            "response_type": "code",
            "redirect_uri": settings.TIKTOK_REDIRECT_URI,
            "state": state,
        }
        return f"{cls.AUTHORIZE_URL}?{urlencode(params)}"

    # ------------------------------------------------------------------
    # Token exchange
    # ------------------------------------------------------------------

    @classmethod
    def exchange_code_for_token(cls, code: str) -> dict[str, Any]:
        data = {
            "client_key": settings.TIKTOK_CLIENT_KEY,
            "client_secret": settings.TIKTOK_CLIENT_SECRET,
            "code": code,
            "grant_type": "authorization_code",
            "redirect_uri": settings.TIKTOK_REDIRECT_URI,
        }
        with httpx.Client(timeout=30.0) as client:
            resp = client.post(
                cls.TOKEN_URL,
                data=data,
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            )
        return cls._raise_or_json(resp, "exchange_code_for_token")

    @classmethod
    def refresh_access_token(cls, refresh_token: str) -> dict[str, Any]:
        data = {
            "client_key": settings.TIKTOK_CLIENT_KEY,
            "client_secret": settings.TIKTOK_CLIENT_SECRET,
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
        }
        with httpx.Client(timeout=30.0) as client:
            resp = client.post(
                cls.REFRESH_URL,
                data=data,
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            )
        return cls._raise_or_json(resp, "refresh_access_token")

    # ------------------------------------------------------------------
    # User info
    # ------------------------------------------------------------------

    @classmethod
    def fetch_user_info(cls, access_token: str) -> dict[str, Any]:
        params = {
            "fields": "open_id,union_id,avatar_url,display_name,username",
        }
        with httpx.Client(timeout=30.0) as client:
            resp = client.get(
                cls.USER_INFO_URL,
                params=params,
                headers={"Authorization": f"Bearer {access_token}"},
            )
        payload = cls._raise_or_json(resp, "fetch_user_info")
        return (payload.get("data") or {}).get("user") or {}

    # ------------------------------------------------------------------
    # Persistence
    # ------------------------------------------------------------------

    @staticmethod
    @transaction.atomic
    def save_account(
        *,
        client,
        connected_by,
        token_payload: dict[str, Any],
        user_info: dict[str, Any],
        granted_scopes: list[str] | None = None,
    ) -> TikTokAccount:
        access_token = token_payload.get("access_token")
        refresh_token = token_payload.get("refresh_token")
        open_id = token_payload.get("open_id") or user_info.get("open_id")

        if not access_token or not refresh_token or not open_id:
            raise TikTokOAuthError(
                "TikTok token payload missing access_token/refresh_token/open_id."
            )

        now = timezone.now()
        access_expires_in = int(token_payload.get("expires_in") or 0)
        refresh_expires_in = int(token_payload.get("refresh_expires_in") or 0)

        scope_str = token_payload.get("scope") or ""
        scopes = (
            granted_scopes
            or [s for s in scope_str.split(",") if s]
            or list(settings.TIKTOK_OAUTH_SCOPES)
        )

        account, created = TikTokAccount.objects.update_or_create(
            client=client,
            open_id=open_id,
            defaults={
                "union_id": token_payload.get("union_id") or user_info.get("union_id", "") or "",
                "display_name": user_info.get("display_name", "") or "",
                "username": user_info.get("username", "") or "",
                "avatar_url": user_info.get("avatar_url", "") or "",
                "access_token": encrypt_token(access_token),
                "refresh_token": encrypt_token(refresh_token),
                "access_token_expires_at": (
                    now + timedelta(seconds=access_expires_in)
                    if access_expires_in
                    else None
                ),
                "refresh_token_expires_at": (
                    now + timedelta(seconds=refresh_expires_in)
                    if refresh_expires_in
                    else None
                ),
                "scopes": scopes,
                "connected_by": connected_by,
                "is_active": True,
            },
        )
        logger.info(
            "TikTok account %s for client=%s open_id=%s",
            "created" if created else "updated",
            client.pk,
            open_id,
        )
        return account

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    @staticmethod
    def _raise_or_json(resp: httpx.Response, op: str) -> dict[str, Any]:
        try:
            data = resp.json()
        except Exception as exc:
            logger.error("TikTok %s: non-JSON response %s", op, resp.text[:300])
            raise TikTokOAuthError(f"TikTok {op}: non-JSON response") from exc

        # TikTok wraps errors under .error or .data.error depending on endpoint.
        err_block = (
            data.get("error")
            if isinstance(data, dict) and isinstance(data.get("error"), dict)
            else None
        )
        if (
            resp.status_code >= 400
            or (err_block and err_block.get("code") not in ("ok", "", None, 0))
        ):
            msg = (
                err_block.get("message")
                if err_block
                else str(data)[:300]
            )
            logger.error("TikTok %s failed: %s", op, msg)
            raise TikTokOAuthError(f"TikTok {op}: {msg}")
        return data
