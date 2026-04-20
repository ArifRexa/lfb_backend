"""
Qwilr API integration.

Creates/updates Qwilr pages from templates using substitution tokens.
Docs: https://docs.qwilr.com/docs/getting-started/quick-start

Authentication: Bearer token (from Qwilr account settings → API).
Base URL: https://api.qwilr.com/v1 (override via QWILR_API_BASE_URL).

Substitutions: Qwilr tokens are **string-only**. Pre-format numbers and dates
on the caller side (see `qwilr_mappers.py`).
"""

from __future__ import annotations

import logging
from typing import Any

import requests
from django.conf import settings

logger = logging.getLogger(__name__)


class QwilrAPIError(RuntimeError):
    """Raised on any non-2xx response from the Qwilr API."""

    def __init__(self, message: str, status_code: int | None = None, response_body: Any = None):
        super().__init__(message)
        self.status_code = status_code
        self.response_body = response_body


class QwilrService:
    """Thin HTTP wrapper over the Qwilr REST API."""

    DEFAULT_TIMEOUT_SECONDS = 30
    SHARE_URL_CANDIDATE_FIELDS = (
        "shareUrl",
        "liveUrl",
        "publishedUrl",
        "url",
        "shareLink",
    )

    # ---------- configuration ----------

    @classmethod
    def get_api_token(cls) -> str | None:
        return getattr(settings, "QWILR_API_TOKEN", "") or None

    @classmethod
    def get_base_url(cls) -> str:
        return (getattr(settings, "QWILR_API_BASE_URL", "") or "https://api.qwilr.com/v1").rstrip("/")

    @classmethod
    def is_configured(cls) -> bool:
        return bool(cls.get_api_token())

    @classmethod
    def _headers(cls) -> dict[str, str]:
        token = cls.get_api_token()
        if not token:
            raise QwilrAPIError("QWILR_API_TOKEN is not configured in settings.")
        return {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

    # ---------- low-level HTTP ----------

    @classmethod
    def _request(
        cls,
        method: str,
        path: str,
        *,
        json_body: dict | None = None,
        params: dict | None = None,
    ) -> dict:
        url = f"{cls.get_base_url()}{path}"
        try:
            response = requests.request(
                method=method,
                url=url,
                headers=cls._headers(),
                json=json_body,
                params=params,
                timeout=cls.DEFAULT_TIMEOUT_SECONDS,
            )
        except requests.RequestException as exc:
            raise QwilrAPIError(f"Qwilr request failed: {exc}") from exc

        if not (200 <= response.status_code < 300):
            body: Any
            try:
                body = response.json()
            except ValueError:
                body = response.text[:500]
            raise QwilrAPIError(
                f"Qwilr {method} {path} returned {response.status_code}: {body}",
                status_code=response.status_code,
                response_body=body,
            )

        if not response.content:
            return {}
        try:
            return response.json()
        except ValueError:
            return {"raw": response.text}

    # ---------- pages ----------

    @classmethod
    def create_page_from_template(
        cls,
        template_id: str,
        name: str,
        substitutions: dict[str, Any] | None = None,
        published: bool | None = None,
        metadata: dict | None = None,
        tags: list[str] | None = None,
    ) -> dict:
        """POST /pages — creates a new page from a template.

        Returns the parsed response body; typical fields include `id` and
        one of shareUrl/liveUrl/url.
        """
        if not template_id:
            raise QwilrAPIError("template_id is required")
        if published is None:
            published = bool(getattr(settings, "QWILR_PUBLISH_ON_CREATE", True))

        payload: dict[str, Any] = {
            "templateId": template_id,
            "name": name or "Untitled Proposal",
            "published": published,
            "substitutions": substitutions or {},
        }
        if metadata:
            payload["metadata"] = metadata
        if tags:
            payload["tags"] = tags

        return cls._request("POST", "/pages", json_body=payload)

    @classmethod
    def update_page(
        cls,
        page_id: str,
        substitutions: dict[str, Any] | None = None,
        published: bool | None = None,
        metadata: dict | None = None,
    ) -> dict:
        """PATCH /pages/{id} — updates an existing page in place."""
        if not page_id:
            raise QwilrAPIError("page_id is required")
        payload: dict[str, Any] = {}
        if substitutions is not None:
            payload["substitutions"] = substitutions
        if published is not None:
            payload["published"] = published
        if metadata is not None:
            payload["metadata"] = metadata
        if not payload:
            raise QwilrAPIError("update_page requires at least one field to change")
        return cls._request("PATCH", f"/pages/{page_id}", json_body=payload)

    @classmethod
    def get_page(cls, page_id: str, expand: list[str] | None = None) -> dict:
        """GET /pages/{id}. Optionally expand metadata, acceptance, etc."""
        if not page_id:
            raise QwilrAPIError("page_id is required")
        params = {"expand": ",".join(expand)} if expand else None
        return cls._request("GET", f"/pages/{page_id}", params=params)

    # ---------- helpers ----------

    @classmethod
    def extract_share_url(cls, page_response: dict) -> str:
        """Qwilr's response field for the public URL has varied across docs
        (shareUrl / liveUrl / publishedUrl / url). Try them in order."""
        for field in cls.SHARE_URL_CANDIDATE_FIELDS:
            value = page_response.get(field)
            if isinstance(value, str) and value.startswith("http"):
                return value
            if isinstance(value, dict):
                nested = value.get("url") or value.get("link")
                if isinstance(nested, str) and nested.startswith("http"):
                    return nested
        # Some Qwilr payloads nest the URL under "page" or "publishing".
        for container_key in ("page", "publishing", "document"):
            container = page_response.get(container_key)
            if isinstance(container, dict):
                url = cls.extract_share_url(container)
                if url:
                    return url
        return ""

    @classmethod
    def extract_page_id(cls, page_response: dict) -> str:
        for field in ("id", "pageId", "_id"):
            value = page_response.get(field)
            if isinstance(value, str) and value:
                return value
        page = page_response.get("page")
        if isinstance(page, dict):
            return cls.extract_page_id(page)
        return ""

    # ---------- template resolution ----------

    @classmethod
    def resolve_template_id(cls, proposal_type: str) -> str:
        """Pick the template id for a proposal type, falling back to default."""
        per_type = {
            "merchandise": getattr(settings, "QWILR_TEMPLATE_MERCHANDISE_ID", "") or "",
            "design": getattr(settings, "QWILR_TEMPLATE_DESIGN_DEV_ID", "") or "",
            "branding": getattr(settings, "QWILR_TEMPLATE_DESIGN_DEV_ID", "") or "",
            "website": getattr(settings, "QWILR_TEMPLATE_DESIGN_DEV_ID", "") or "",
            "print": getattr(settings, "QWILR_TEMPLATE_DESIGN_DEV_ID", "") or "",
            "photography": getattr(settings, "QWILR_TEMPLATE_DESIGN_DEV_ID", "") or "",
        }.get(proposal_type or "", "")
        return per_type or getattr(settings, "QWILR_DEFAULT_TEMPLATE_ID", "") or ""
