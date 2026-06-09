"""Fetch insights for a deployed TikTok ContentItem.

TikTok exposes per-video stats via /v2/video/query/. The fields available
depend on the app's approved product (Display API vs. Business / Research
API). We request the safe subset: view_count, like_count, comment_count,
share_count. Reach is approximated by view_count.
"""

from __future__ import annotations

import logging
from typing import Any

import httpx

from social.constants import PLATFORM_TO_PROVIDER, PlatformChoices, SocialProviderChoices
from social.models import ClientSocialAccount, ContentItem
from social.services.tiktok_tokens import get_valid_access_token

logger = logging.getLogger(__name__)

QUERY_URL = "https://open.tiktokapis.com/v2/video/query/"

FIELDS = [
    "id",
    "create_time",
    "share_url",
    "title",
    "view_count",
    "like_count",
    "comment_count",
    "share_count",
]


class TikTokMetricsError(Exception):
    pass


def fetch_for_item(item: ContentItem) -> dict[str, Any] | None:
    if item.platform != PlatformChoices.TIKTOK:
        return None
    if not item.deployed_platform_id:
        return None

    account = _resolve_account(item)
    if not account:
        logger.warning(
            "ContentItem %s has no TikTok link; skipping metrics.", item.pk
        )
        return None

    token = get_valid_access_token(account)
    payload = {
        "filters": {"video_ids": [item.deployed_platform_id]},
    }
    params = {"fields": ",".join(FIELDS)}

    with httpx.Client(timeout=30.0) as client:
        resp = client.post(
            QUERY_URL,
            params=params,
            json=payload,
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
            },
        )

    try:
        data = resp.json()
    except Exception as exc:
        raise TikTokMetricsError(
            f"TikTok metrics non-JSON response (status {resp.status_code})"
        ) from exc

    err = (data.get("error") or {}) if isinstance(data, dict) else {}
    if resp.status_code >= 400 or (err and err.get("code") not in ("ok", "", None, 0)):
        raise TikTokMetricsError(
            f"TikTok metrics: {err.get('message') or str(data)[:300]}"
        )

    videos = (data.get("data") or {}).get("videos") or []
    if not videos:
        return None
    v = videos[0]

    view_count = int(v.get("view_count") or 0)
    like_count = int(v.get("like_count") or 0)
    comment_count = int(v.get("comment_count") or 0)
    share_count = int(v.get("share_count") or 0)
    interactions = like_count + comment_count + share_count
    engagement_rate = round((interactions / view_count * 100), 2) if view_count else 0

    return {
        "reach": view_count,
        "impressions": view_count,
        "engagement_count": interactions,
        "engagement_rate": engagement_rate,
        "saves": 0,
        "shares": share_count,
        "comments": comment_count,
        "raw_payload": data,
    }


def _resolve_account(item: ContentItem):
    provider = PLATFORM_TO_PROVIDER.get(item.platform)
    if provider != SocialProviderChoices.TIKTOK:
        return None

    link = (
        ClientSocialAccount.objects.select_related("tiktok_account")
        .filter(
            client=item.client,
            provider=SocialProviderChoices.TIKTOK,
            is_default=True,
            is_active=True,
        )
        .first()
    )
    if not link or not link.tiktok_account or not link.tiktok_account.is_active:
        return None
    return link.tiktok_account
