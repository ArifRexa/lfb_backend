"""TikTok token refresh helper.

Both publishing and metrics ingestion need a fresh access token. TikTok
access tokens last ~24h; refresh tokens ~1 year on a sliding window.
This module centralises the refresh-if-needed logic so callers don't
each re-implement it.
"""

from __future__ import annotations

import logging
from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from social.models import TikTokAccount
from social.services.tiktok_oauth import TikTokOAuthError, TikTokOAuthService
from social.utils.encryption import decrypt_token, encrypt_token

logger = logging.getLogger(__name__)

# Refresh proactively when there's less than this much life left.
ACCESS_REFRESH_LEEWAY = timedelta(minutes=15)


def get_valid_access_token(account: TikTokAccount, force_refresh: bool = False) -> str:
    """Return a decrypted access token, refreshing if near expiry.

    Persists the refreshed token (encrypted) back to the account.
    Raises `TikTokOAuthError` if refresh fails.
    """
    needs_refresh = force_refresh or _is_expiring(account)

    if not needs_refresh:
        token = decrypt_token(account.access_token)
        if token:
            return token

    refresh_token = decrypt_token(account.refresh_token)
    if not refresh_token:
        raise TikTokOAuthError(
            f"TikTokAccount {account.pk} has no refresh token; user must reconnect."
        )

    payload = TikTokOAuthService.refresh_access_token(refresh_token)

    new_access = payload.get("access_token")
    new_refresh = payload.get("refresh_token") or refresh_token
    expires_in = int(payload.get("expires_in") or 0)
    refresh_expires_in = int(payload.get("refresh_expires_in") or 0)
    if not new_access:
        raise TikTokOAuthError("TikTok refresh did not return an access_token.")

    now = timezone.now()
    with transaction.atomic():
        account.access_token = encrypt_token(new_access)
        account.refresh_token = encrypt_token(new_refresh)
        account.access_token_expires_at = (
            now + timedelta(seconds=expires_in) if expires_in else None
        )
        if refresh_expires_in:
            account.refresh_token_expires_at = now + timedelta(
                seconds=refresh_expires_in
            )
        account.save(
            update_fields=[
                "access_token",
                "refresh_token",
                "access_token_expires_at",
                "refresh_token_expires_at",
                "updated_at",
            ]
        )

    logger.info("Refreshed TikTok token for account=%s", account.pk)
    return new_access


def _is_expiring(account: TikTokAccount) -> bool:
    expires = account.access_token_expires_at
    if not expires:
        return True
    return expires - timezone.now() <= ACCESS_REFRESH_LEEWAY
