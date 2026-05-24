"""Fetch insights for a deployed ContentItem on Facebook or Instagram.

Returns a normalised dict the Celery ingestion task writes into
`PerformanceMetric` rows. Raw Graph payload is preserved on the model.

Available metrics differ by media type:
    - IG Reels:    plays, reach, total_interactions, likes, comments, shares, saved
    - IG Image:    impressions, reach, engagement, likes, comments, saved
    - IG Carousel: impressions, reach, engagement, likes, comments, saved
    - IG Story:    impressions, reach, exits, replies, taps_forward, taps_back
    - FB Post:     post_impressions, post_engaged_users, post_reactions_by_type_total,
                   post_clicks, post_video_views (if video)
"""

from __future__ import annotations

import logging
from typing import Any

import httpx
from django.conf import settings

from social.constants import PlatformChoices
from social.models import ContentItem
from social.utils.encryption import decrypt_token

logger = logging.getLogger(__name__)


class MetaMetricsError(Exception):
    pass


_IG_METRICS_BY_PLATFORM: dict[str, list[str]] = {
    PlatformChoices.IG_REEL: [
        "reach",
        "plays",
        "likes",
        "comments",
        "shares",
        "saved",
        "total_interactions",
    ],
    PlatformChoices.IG_GRID: [
        "impressions",
        "reach",
        "likes",
        "comments",
        "shares",
        "saved",
        "total_interactions",
    ],
    PlatformChoices.IG_CAROUSEL: [
        "impressions",
        "reach",
        "likes",
        "comments",
        "shares",
        "saved",
        "total_interactions",
    ],
    PlatformChoices.IG_STORY: [
        "impressions",
        "reach",
        "replies",
        "taps_forward",
        "taps_back",
        "exits",
    ],
}

_FB_POST_METRICS = [
    "post_impressions",
    "post_impressions_unique",
    "post_engaged_users",
    "post_reactions_by_type_total",
    "post_clicks",
    "post_video_views",
]


def fetch_for_item(item: ContentItem) -> dict[str, Any] | None:
    """Return a normalised metrics dict or None if not available."""
    if not item.deployed_platform_id:
        return None

    page = _resolve_page(item)
    if not page:
        logger.warning(
            "ContentItem %s has no resolvable MetaPage link; skipping metrics.",
            item.pk,
        )
        return None

    token = decrypt_token(page.page_access_token)
    if not token:
        raise MetaMetricsError(
            f"MetaPage {page.pk} token failed to decrypt."
        )

    if item.platform in _IG_METRICS_BY_PLATFORM:
        return _fetch_ig(item, token)
    if item.platform in (PlatformChoices.FB_POST, PlatformChoices.FB_STORY):
        return _fetch_fb_post(item, token)

    logger.info(
        "Platform %s has no Meta metrics handler.", item.platform
    )
    return None


# ----------------------------------------------------------------------
# Instagram
# ----------------------------------------------------------------------


def _fetch_ig(item: ContentItem, token: str) -> dict[str, Any]:
    metrics = _IG_METRICS_BY_PLATFORM[item.platform]
    raw = _graph_get(
        item.deployed_platform_id,
        params={"metric": ",".join(metrics), "access_token": token},
    )

    bucket: dict[str, int] = {}
    for entry in raw.get("data", []) or []:
        name = entry.get("name")
        values = entry.get("values") or []
        value = values[0].get("value") if values else 0
        bucket[name] = _coerce_int(value)

    reach = bucket.get("reach", 0)
    impressions = bucket.get("impressions") or bucket.get("plays") or 0
    likes = bucket.get("likes", 0)
    comments = bucket.get("comments", 0)
    shares = bucket.get("shares", 0)
    saves = bucket.get("saved", 0)
    interactions = bucket.get("total_interactions", likes + comments + shares + saves)
    engagement_rate = round((interactions / reach * 100), 2) if reach else 0

    return {
        "reach": reach,
        "impressions": impressions,
        "engagement_count": interactions,
        "engagement_rate": engagement_rate,
        "saves": saves,
        "shares": shares,
        "comments": comments,
        "raw_payload": raw,
    }


# ----------------------------------------------------------------------
# Facebook
# ----------------------------------------------------------------------


def _fetch_fb_post(item: ContentItem, token: str) -> dict[str, Any]:
    raw = _graph_get(
        f"{item.deployed_platform_id}/insights",
        params={"metric": ",".join(_FB_POST_METRICS), "access_token": token},
    )

    bucket: dict[str, Any] = {}
    for entry in raw.get("data", []) or []:
        name = entry.get("name")
        values = entry.get("values") or []
        bucket[name] = values[0].get("value") if values else 0

    impressions = _coerce_int(bucket.get("post_impressions"))
    reach = _coerce_int(bucket.get("post_impressions_unique"))
    engaged_users = _coerce_int(bucket.get("post_engaged_users"))

    reactions_value = bucket.get("post_reactions_by_type_total") or {}
    if isinstance(reactions_value, dict):
        likes = sum(_coerce_int(v) for v in reactions_value.values())
    else:
        likes = _coerce_int(reactions_value)

    # Comment + share counts come from the post node itself.
    post_meta = _graph_get(
        item.deployed_platform_id,
        params={
            "fields": "shares,comments.summary(true)",
            "access_token": token,
        },
    )
    shares = _coerce_int((post_meta.get("shares") or {}).get("count"))
    comments = _coerce_int(
        ((post_meta.get("comments") or {}).get("summary") or {}).get("total_count")
    )

    interactions = likes + comments + shares
    engagement_rate = round((interactions / reach * 100), 2) if reach else 0

    return {
        "reach": reach,
        "impressions": impressions,
        "engagement_count": interactions or engaged_users,
        "engagement_rate": engagement_rate,
        "saves": 0,  # FB feed posts do not expose saves
        "shares": shares,
        "comments": comments,
        "raw_payload": {"insights": raw, "post": post_meta},
    }


# ----------------------------------------------------------------------
# Helpers
# ----------------------------------------------------------------------


def _resolve_page(item: ContentItem):
    """Pick the MetaPage that should own this item's metrics call."""
    from social.constants import (  # local to avoid cycle in some import orders
        PLATFORM_TO_PROVIDER,
        SocialProviderChoices,
    )
    from social.models import ClientSocialAccount

    provider = PLATFORM_TO_PROVIDER.get(item.platform)
    if provider not in (
        SocialProviderChoices.FACEBOOK,
        SocialProviderChoices.INSTAGRAM,
    ):
        return None

    link = (
        ClientSocialAccount.objects.select_related("meta_page", "meta_page__account")
        .filter(
            client=item.client,
            provider=provider,
            is_default=True,
            is_active=True,
        )
        .first()
    )
    if not link or not link.meta_page or not link.meta_page.is_active:
        return None
    return link.meta_page


def _graph_get(path: str, params: dict) -> dict[str, Any]:
    version = getattr(settings, "META_GRAPH_API_VERSION", "v21.0")
    url = f"https://graph.facebook.com/{version}/{path.lstrip('/')}"
    with httpx.Client(timeout=30.0) as client:
        resp = client.get(url, params=params)
    try:
        data = resp.json()
    except Exception as exc:
        raise MetaMetricsError(
            f"Meta metrics non-JSON response from {path}"
        ) from exc
    if resp.status_code >= 400 or "error" in data:
        err = data.get("error", {}) if isinstance(data, dict) else {}
        msg = err.get("message") or str(data)[:300]
        raise MetaMetricsError(f"Meta metrics {path}: {msg}")
    return data


def _coerce_int(value) -> int:
    if value is None:
        return 0
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0
