"""Fetch paid ads performance via the Meta Marketing API.

Uses the long-lived **user** access token on `MetaAccount` (not the page token).
Requires OAuth scopes `ads_read` (and typically `business_management`).

Docs: https://developers.facebook.com/docs/marketing-api/insights
"""

from __future__ import annotations

import json
import logging
from datetime import date, timedelta
from typing import Any

import httpx
from django.conf import settings

from social.models import MetaAccount
from social.utils.encryption import decrypt_token

logger = logging.getLogger(__name__)


class MetaAdsMetricsError(Exception):
    pass


_ACCOUNT_METRICS = (
    "impressions",
    "reach",
    "spend",
    "clicks",
    "cpc",
    "cpm",
    "ctr",
    "frequency",
    "inline_link_clicks",
)

_LEVEL_FIELDS: dict[str, list[str]] = {
    "account": list(_ACCOUNT_METRICS),
    "campaign": ["campaign_id", "campaign_name", *_ACCOUNT_METRICS],
    "adset": ["adset_id", "adset_name", "campaign_id", "campaign_name", *_ACCOUNT_METRICS],
    "ad": [
        "ad_id",
        "ad_name",
        "adset_id",
        "adset_name",
        "campaign_id",
        "campaign_name",
        *_ACCOUNT_METRICS,
    ],
}

_VALID_LEVELS = frozenset(_LEVEL_FIELDS)
_VALID_PLATFORMS = frozenset({"facebook", "instagram", "audience_network", "messenger"})
_AD_ACCOUNT_FIELDS = "id,name,account_id,account_status,currency,amount_spent"
_ADS_SCOPES = frozenset({"ads_read", "ads_management"})
_INGEST_RANGE = "30d"
_INGEST_PLATFORMS: tuple[str | None, ...] = (None, "instagram", "facebook")


def list_ad_accounts(*, client_id: int) -> list[dict[str, Any]]:
    """Ad accounts the connected Meta user can access for this client."""
    account, token = _resolve_meta_account(client_id)
    _ensure_ads_scopes(account, verify_live=True)

    by_id: dict[str, dict[str, Any]] = {}
    errors: list[str] = []

    for label, fetcher in (
        ("user_adaccounts", lambda: _fetch_user_adaccounts(account.meta_user_id, token)),
        ("me_adaccounts", lambda: _fetch_me_adaccounts(token)),
        ("me_adaccounts_field", lambda: _fetch_me_adaccounts_field(token)),
        ("business_ad_accounts", lambda: _fetch_business_ad_accounts(token)),
    ):
        try:
            for row in fetcher():
                by_id[row["id"]] = row
        except MetaAdsMetricsError as exc:
            errors.append(f"{label}: {exc}")
            logger.warning("Ad account discovery via %s failed: %s", label, exc)

    if by_id:
        return sorted(by_id.values(), key=lambda r: r.get("name") or r.get("id") or "")

    detail = " ".join(errors) if errors else "No discovery strategies returned data."
    raise MetaAdsMetricsError(
        "Could not list ad accounts. "
        "Re-connect Meta after adding ads_read and ads_management to META_OAUTH_SCOPES, "
        "and ensure this Facebook user has advertiser access to at least one ad account "
        f"in Business Manager. Details: {detail}"
    )


def fetch_ads_insights(
    *,
    client_id: int,
    ad_account_id: str,
    period_start: date,
    period_end: date,
    level: str = "account",
    platform: str | None = None,
) -> dict[str, Any]:
    """Pull insights for one ad account over an inclusive date range."""
    if level not in _VALID_LEVELS:
        raise MetaAdsMetricsError(
            f"Invalid level {level!r}. Use one of: {', '.join(sorted(_VALID_LEVELS))}."
        )
    if platform and platform not in _VALID_PLATFORMS:
        raise MetaAdsMetricsError(
            f"Invalid platform {platform!r}. Use: facebook, instagram."
        )

    account, token = _resolve_meta_account(client_id)
    _ensure_ads_scopes(account)
    act_id = _normalize_ad_account_id(ad_account_id)

    params: dict[str, Any] = {
        "access_token": token,
        "fields": ",".join(_LEVEL_FIELDS[level]),
        "time_range": json.dumps(
            {"since": period_start.isoformat(), "until": period_end.isoformat()}
        ),
        "level": level,
        "limit": 500,
    }
    if platform:
        params["filtering"] = json.dumps(
            [
                {
                    "field": "publisher_platform",
                    "operator": "IN",
                    "value": [platform],
                }
            ]
        )

    raw = _graph_get(f"{act_id}/insights", params, timeout=60.0)
    rows = [_normalize_insight_row(row) for row in raw.get("data", []) or []]

    summary = _summarize_rows(rows) if level == "account" else {}
    return {
        "ad_account_id": act_id,
        "level": level,
        "platform": platform,
        "period_start": period_start,
        "period_end": period_end,
        "summary": summary,
        "rows": rows,
        "raw_paging": raw.get("paging"),
    }


def resolve_period(range_str: str) -> tuple[date, date]:
    """Map ?range= query values to inclusive (start, end) dates."""
    end = date.today()
    if range_str == "7d":
        start = end - timedelta(days=7)
    elif range_str == "30d":
        start = end - timedelta(days=30)
    elif range_str == "90d":
        start = end - timedelta(days=90)
    elif range_str == "month":
        start = end.replace(day=1)
    else:
        raise MetaAdsMetricsError(
            f"Invalid range {range_str!r}. Use 7d, 30d, 90d, or month."
        )
    return start, end


def prior_period(start: date, end: date) -> tuple[date, date]:
    """Previous period of equal length immediately before start."""
    length = (end - start).days + 1
    prior_end = start - timedelta(days=1)
    prior_start = prior_end - timedelta(days=length - 1)
    return prior_start, prior_end


def capture_ads_snapshot(
    *,
    client_id: int,
    ad_account_id: str,
    range_str: str = _INGEST_RANGE,
    level: str = "account",
    platform: str | None = None,
) -> dict[str, Any]:
    """Fetch current + prior insights for persistence or live API responses."""
    period_start, period_end = resolve_period(range_str)
    prior_start, prior_end = prior_period(period_start, period_end)

    current = fetch_ads_insights(
        client_id=client_id,
        ad_account_id=ad_account_id,
        period_start=period_start,
        period_end=period_end,
        level=level,
        platform=platform,
    )
    prior_summary: dict[str, Any] = {}
    if level == "account":
        prior = fetch_ads_insights(
            client_id=client_id,
            ad_account_id=ad_account_id,
            period_start=prior_start,
            period_end=prior_end,
            level="account",
            platform=platform,
        )
        prior_summary = prior.get("summary") or {}

    cur = current.get("summary") or {}
    return {
        "ad_account_id": current["ad_account_id"],
        "period_start": period_start,
        "period_end": period_end,
        "prior_period_start": prior_start,
        "prior_period_end": prior_end,
        "level": level,
        "platform": platform or "",
        "summary": cur,
        "prior_summary": prior_summary,
        "rows": current.get("rows", []),
        "raw_payload": {"current": current, "prior": prior_summary},
    }


def persist_ads_snapshot(
    *,
    client_id: int,
    ad_account_id: str,
    ad_account_name: str = "",
    range_str: str = _INGEST_RANGE,
    level: str = "account",
    platform: str | None = None,
) -> "AdsPerformanceMetric":
    """Fetch ads insights and store one snapshot row."""
    from django.utils import timezone

    from social.models import AdsPerformanceMetric

    snapshot = capture_ads_snapshot(
        client_id=client_id,
        ad_account_id=ad_account_id,
        range_str=range_str,
        level=level,
        platform=platform,
    )
    cur = snapshot["summary"]
    prv = snapshot["prior_summary"]
    meta_account = (
        MetaAccount.objects.filter(client_id=client_id, is_active=True)
        .order_by("-last_synced_at", "-id")
        .first()
    )

    return AdsPerformanceMetric.objects.create(
        client_id=client_id,
        meta_account=meta_account,
        ad_account_id=snapshot["ad_account_id"],
        ad_account_name=ad_account_name,
        captured_at=timezone.now(),
        period_start=snapshot["period_start"],
        period_end=snapshot["period_end"],
        level=level,
        platform=snapshot["platform"],
        impressions=int(cur.get("impressions") or 0),
        reach=int(cur.get("reach") or 0),
        spend=cur.get("spend") or 0,
        clicks=int(cur.get("clicks") or 0),
        cpc=cur.get("cpc") or 0,
        cpm=cur.get("cpm") or 0,
        ctr=cur.get("ctr") or 0,
        frequency=cur.get("frequency") or 0,
        inline_link_clicks=int(cur.get("inline_link_clicks") or 0),
        prior_period_start=snapshot["prior_period_start"],
        prior_period_end=snapshot["prior_period_end"],
        prior_impressions=int(prv.get("impressions") or 0),
        prior_reach=int(prv.get("reach") or 0),
        prior_spend=prv.get("spend") or 0,
        prior_clicks=int(prv.get("clicks") or 0),
        raw_payload=_json_safe(snapshot["raw_payload"]),
    )


def ingest_client_ads_metrics(*, client_id: int) -> dict[str, Any]:
    """Pull and store account-level ads snapshots for all ad accounts on a client."""
    captured = 0
    failed = 0
    errors: list[str] = []

    ad_accounts = list_ad_accounts(client_id=client_id)
    for ad in ad_accounts:
        for platform in _INGEST_PLATFORMS:
            try:
                persist_ads_snapshot(
                    client_id=client_id,
                    ad_account_id=ad["id"],
                    ad_account_name=ad.get("name", ""),
                    platform=platform,
                )
                captured += 1
            except MetaAdsMetricsError as exc:
                failed += 1
                errors.append(f"{ad.get('id')}/{platform or 'all'}: {exc}")
                logger.warning(
                    "Ads ingest failed client=%s ad=%s platform=%s: %s",
                    client_id,
                    ad.get("id"),
                    platform,
                    exc,
                )

    return {
        "client_id": client_id,
        "captured": captured,
        "failed": failed,
        "ad_accounts": len(ad_accounts),
        "errors": errors[:10],
    }


def latest_stored_ads_metric(
    *,
    client_id: int,
    ad_account_id: str,
    period_start: date | None = None,
    period_end: date | None = None,
    level: str = "account",
    platform: str | None = None,
) -> "AdsPerformanceMetric | None":
    """Return the newest stored snapshot for the given dimensions."""
    from social.models import AdsPerformanceMetric

    act_id = _normalize_ad_account_id(ad_account_id)
    platform_value = platform or ""
    base_qs = AdsPerformanceMetric.objects.filter(
        client_id=client_id,
        ad_account_id=act_id,
        level=level,
        platform=platform_value,
    )

    if period_start and period_end:
        exact = (
            base_qs.filter(period_start=period_start, period_end=period_end)
            .order_by("-captured_at")
            .first()
        )
        if exact:
            return exact

    return base_qs.order_by("-captured_at").first()


def list_stored_ad_accounts(*, client_id: int) -> list[dict[str, Any]]:
    """Ad accounts that have at least one stored ads performance snapshot."""
    from social.models import AdsPerformanceMetric

    rows = (
        AdsPerformanceMetric.objects.filter(client_id=client_id)
        .order_by("ad_account_id", "-captured_at")
        .distinct("ad_account_id")
    )
    return [
        {
            "id": row.ad_account_id,
            "name": row.ad_account_name,
            "last_captured_at": row.captured_at,
            "period_start": row.period_start,
            "period_end": row.period_end,
        }
        for row in rows
    ]


def ads_metric_to_response(
    metric: "AdsPerformanceMetric",
    *,
    range_str: str | None = None,
) -> dict[str, Any]:
    """Serialize a stored snapshot into the ads_performance API shape."""
    cur = {
        "impressions": metric.impressions,
        "reach": metric.reach,
        "spend": float(metric.spend),
        "clicks": metric.clicks,
        "cpc": float(metric.cpc),
        "cpm": float(metric.cpm),
        "ctr": float(metric.ctr),
        "frequency": float(metric.frequency),
        "inline_link_clicks": metric.inline_link_clicks,
    }
    prv = {
        "spend": float(metric.prior_spend),
        "impressions": metric.prior_impressions,
        "reach": metric.prior_reach,
        "clicks": metric.prior_clicks,
    }

    def delta_pct(current, prior):
        if not prior:
            return 0
        if not current:
            return -100
        return round(((float(current) - float(prior)) / float(prior)) * 100, 1)

    rows = (metric.raw_payload or {}).get("current", {}).get("rows", [])
    platform = metric.platform or None
    return {
        "client_id": metric.client_id,
        "range": range_str or _INGEST_RANGE,
        "period_start": metric.period_start,
        "period_end": metric.period_end,
        "prior_period_start": metric.prior_period_start,
        "prior_period_end": metric.prior_period_end,
        "ad_account_id": metric.ad_account_id,
        "level": metric.level,
        "platform": platform,
        "captured_at": metric.captured_at,
        "source": "database",
        "summary": {
            **cur,
            "spend_delta_pct": delta_pct(cur.get("spend"), prv.get("spend")),
            "impressions_delta_pct": delta_pct(
                cur.get("impressions"), prv.get("impressions")
            ),
            "reach_delta_pct": delta_pct(cur.get("reach"), prv.get("reach")),
            "clicks_delta_pct": delta_pct(cur.get("clicks"), prv.get("clicks")),
        },
        "rows": rows,
    }


# ----------------------------------------------------------------------
# Internal
# ----------------------------------------------------------------------


def _resolve_meta_account(client_id: int) -> tuple[MetaAccount, str]:
    account = (
        MetaAccount.objects.filter(client_id=client_id, is_active=True)
        .order_by("-last_synced_at", "-id")
        .first()
    )
    if not account:
        raise MetaAdsMetricsError(
            "No active Meta account for this client. Connect Meta from the social panel."
        )
    token = decrypt_token(account.access_token)
    if not token:
        raise MetaAdsMetricsError("Meta user access token could not be decrypted.")
    return account, token


def _resolve_user_token(client_id: int) -> str:
    _account, token = _resolve_meta_account(client_id)
    return token


def _ensure_ads_scopes(account: MetaAccount, *, verify_live: bool = False) -> None:
    granted = set(account.scopes or [])
    if granted and not granted.intersection(_ADS_SCOPES):
        raise MetaAdsMetricsError(
            "Connected Meta account was authorized without ads_read/ads_management. "
            "Add both scopes to META_OAUTH_SCOPES and re-connect Meta for this client."
        )

    if not verify_live:
        return

    token = decrypt_token(account.access_token)
    if not token:
        return
    live_scopes = _debug_token_scopes(token)
    if live_scopes is not None and not live_scopes.intersection(_ADS_SCOPES):
        raise MetaAdsMetricsError(
            "Meta user token does not include ads_read/ads_management. "
            "Re-connect Meta for this client after adding those scopes to META_OAUTH_SCOPES."
        )


def _debug_token_scopes(token: str) -> set[str] | None:
    app_id = getattr(settings, "META_APP_ID", "") or ""
    app_secret = getattr(settings, "META_APP_SECRET", "") or ""
    if not app_id or not app_secret:
        return None
    try:
        data = _graph_get(
            "debug_token",
            {
                "input_token": token,
                "access_token": f"{app_id}|{app_secret}",
            },
            timeout=10.0,
        )
    except MetaAdsMetricsError:
        logger.warning("debug_token scope check skipped after Meta API error")
        return None
    token_data = data.get("data") or {}
    return set(token_data.get("scopes") or [])


def _fetch_user_adaccounts(meta_user_id: str, token: str) -> list[dict[str, Any]]:
    if not meta_user_id:
        return []
    data = _graph_get(
        f"{meta_user_id}/adaccounts",
        {
            "access_token": token,
            "fields": _AD_ACCOUNT_FIELDS,
            "limit": 100,
        },
    )
    return [_normalize_ad_account_row(row) for row in data.get("data", []) or []]


def _fetch_me_adaccounts(token: str) -> list[dict[str, Any]]:
    data = _graph_get(
        "me/adaccounts",
        {
            "access_token": token,
            "fields": _AD_ACCOUNT_FIELDS,
            "limit": 100,
        },
    )
    return [_normalize_ad_account_row(row) for row in data.get("data", []) or []]


def _fetch_me_adaccounts_field(token: str) -> list[dict[str, Any]]:
    data = _graph_get(
        "me",
        {
            "access_token": token,
            "fields": f"adaccounts{{{_AD_ACCOUNT_FIELDS}}}",
        },
    )
    nested = (data.get("adaccounts") or {}).get("data") or []
    return [_normalize_ad_account_row(row) for row in nested]


def _fetch_business_ad_accounts(token: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    businesses = _graph_get(
        "me/businesses",
        {"access_token": token, "fields": "id,name", "limit": 50},
    )
    for business in businesses.get("data", []) or []:
        business_id = business.get("id")
        if not business_id:
            continue
        for edge in ("owned_ad_accounts", "client_ad_accounts"):
            data = _graph_get(
                f"{business_id}/{edge}",
                {
                    "access_token": token,
                    "fields": _AD_ACCOUNT_FIELDS,
                    "limit": 100,
                },
            )
            rows.extend(
                _normalize_ad_account_row(row) for row in data.get("data", []) or []
            )
    return rows


def _normalize_ad_account_row(row: dict[str, Any]) -> dict[str, Any]:
    act_id = row.get("id") or ""
    if act_id and not str(act_id).startswith("act_"):
        act_id = f"act_{act_id}"
    return {
        "id": act_id or row.get("id"),
        "account_id": row.get("account_id"),
        "name": row.get("name", ""),
        "account_status": row.get("account_status"),
        "currency": row.get("currency", ""),
        "amount_spent": _coerce_float(row.get("amount_spent")),
    }


def _normalize_ad_account_id(ad_account_id: str) -> str:
    aid = (ad_account_id or "").strip()
    if not aid:
        raise MetaAdsMetricsError("ad_account_id is required.")
    return aid if aid.startswith("act_") else f"act_{aid}"


def _graph_get(path: str, params: dict[str, Any], *, timeout: float = 30.0) -> dict[str, Any]:
    version = getattr(settings, "META_GRAPH_API_VERSION", "v21.0")
    url = f"https://graph.facebook.com/{version}/{path.lstrip('/')}"
    try:
        with httpx.Client(timeout=timeout) as client:
            resp = client.get(url, params=params)
    except httpx.HTTPError as exc:
        logger.error("Meta ads %s network error: %s", path, exc)
        raise MetaAdsMetricsError(
            f"Meta ads {path}: could not reach Graph API ({exc.__class__.__name__}). "
            "Check network connectivity and retry."
        ) from exc
    try:
        data = resp.json()
    except Exception as exc:
        raise MetaAdsMetricsError(
            f"Meta ads {path}: non-JSON response (status {resp.status_code})"
        ) from exc
    if resp.status_code >= 400 or "error" in data:
        err = data.get("error", {}) if isinstance(data, dict) else {}
        msg = err.get("message") or str(data)[:300]
        code = err.get("code")
        subcode = err.get("error_subcode")
        code_hint = f" (#{code}" + (f", subcode {subcode}" if subcode else "") + ")"
        logger.error("Meta ads %s failed: %s", path, msg)
        raise MetaAdsMetricsError(f"Meta ads {path}: {msg}{code_hint}")
    return data


def _normalize_insight_row(row: dict[str, Any]) -> dict[str, Any]:
    metric_keys = set(_ACCOUNT_METRICS)
    id_name_keys = {
        "campaign_id",
        "campaign_name",
        "adset_id",
        "adset_name",
        "ad_id",
        "ad_name",
        "publisher_platform",
        "date_start",
        "date_stop",
    }
    out: dict[str, Any] = {}
    for key, value in row.items():
        if key in metric_keys:
            out[key] = _coerce_float(value)
        elif key in id_name_keys:
            out[key] = value
        elif key == "actions":
            out[key] = value
    return out


def _summarize_rows(rows: list[dict[str, Any]]) -> dict[str, Any]:
    if not rows:
        return {
            "impressions": 0,
            "reach": 0,
            "spend": 0.0,
            "clicks": 0,
            "cpc": 0.0,
            "cpm": 0.0,
            "ctr": 0.0,
            "inline_link_clicks": 0,
        }
    if len(rows) == 1:
        row = rows[0]
        return {
            "impressions": int(row.get("impressions") or 0),
            "reach": int(row.get("reach") or 0),
            "spend": float(row.get("spend") or 0),
            "clicks": int(row.get("clicks") or 0),
            "cpc": float(row.get("cpc") or 0),
            "cpm": float(row.get("cpm") or 0),
            "ctr": float(row.get("ctr") or 0),
            "inline_link_clicks": int(row.get("inline_link_clicks") or 0),
            "date_start": row.get("date_start"),
            "date_stop": row.get("date_stop"),
        }
    total_spend = sum(float(r.get("spend") or 0) for r in rows)
    total_clicks = sum(int(r.get("clicks") or 0) for r in rows)
    total_impressions = sum(int(r.get("impressions") or 0) for r in rows)
    total_reach = sum(int(r.get("reach") or 0) for r in rows)
    return {
        "impressions": total_impressions,
        "reach": total_reach,
        "spend": round(total_spend, 2),
        "clicks": total_clicks,
        "cpc": round(total_spend / total_clicks, 4) if total_clicks else 0.0,
        "cpm": round((total_spend / total_impressions) * 1000, 4)
        if total_impressions
        else 0.0,
        "ctr": round((total_clicks / total_impressions) * 100, 4)
        if total_impressions
        else 0.0,
        "inline_link_clicks": sum(int(r.get("inline_link_clicks") or 0) for r in rows),
    }


def _coerce_float(value) -> float:
    if value is None:
        return 0.0
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _json_safe(value: Any) -> Any:
    """Recursively coerce values for JSONField / psycopg2 JSON encoding."""
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, dict):
        return {k: _json_safe(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_json_safe(v) for v in value]
    return value
