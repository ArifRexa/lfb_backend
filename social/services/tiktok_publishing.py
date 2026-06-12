"""Publish ContentItems to TikTok via the Content Posting API.

We use the simpler `PULL_FROM_URL` source mode where TikTok downloads the
asset from a URL we provide (the library Asset's public URL). The
alternative chunked upload (`FILE_UPLOAD`) is a future optimisation.

Flow:
    1. POST /v2/post/publish/video/init/ with source=PULL_FROM_URL and the
       publish settings (caption, privacy_level, disable_comment, etc.).
    2. TikTok returns publish_id. We poll /v2/post/publish/status/fetch/
       until status is PUBLISH_COMPLETE / SEND_TO_USER_INBOX / FAILED.
    3. Return {platform_id, permalink_url}. (Permalink only becomes
       discoverable after the user accepts the upload in some flows;
       for direct-publish products it's returned in the status payload.)

NOTE: TikTok's Direct Post product requires audit/approval. Apps in
sandbox mode are limited to inbox-only uploads. The service surfaces
that gracefully — caller can ignore the failure or surface to operator.
"""

from __future__ import annotations

import logging
import time
from typing import Any

import httpx

from social.models import TikTokAccount
from social.services.tiktok_tokens import get_valid_access_token

logger = logging.getLogger(__name__)

DEFAULT_PRIVACY = "SELF_ONLY"  # safe default; override at publish time


class TikTokPublishingError(Exception):
    pass


class TikTokPublishingService:
    INIT_URL = "https://open.tiktokapis.com/v2/post/publish/video/init/"
    STATUS_URL = "https://open.tiktokapis.com/v2/post/publish/status/fetch/"

    STATUS_POLL_INTERVAL = 5.0
    STATUS_POLL_TIMEOUT = 240.0

    def __init__(self, account: TikTokAccount):
        self.account = account
        self.access_token = get_valid_access_token(account)

    def publish_video(
        self,
        *,
        video_url: str,
        caption: str = "",
        privacy_level: str = DEFAULT_PRIVACY,
        disable_duet: bool = False,
        disable_stitch: bool = False,
        disable_comment: bool = False,
        brand_content_toggle: bool = False,
        brand_organic_toggle: bool = False,
    ) -> dict[str, Any]:
        """Publish (or queue for review) a single video by URL.

        Args:
            video_url: public URL TikTok will download from.
            caption: up to 2200 chars; first segment used as description.
            privacy_level: PUBLIC_TO_EVERYONE | MUTUAL_FOLLOW_FRIENDS | SELF_ONLY.
        """
        body = {
            "post_info": {
                "title": caption[:2200] if caption else "",
                "privacy_level": privacy_level,
                "disable_duet": disable_duet,
                "disable_stitch": disable_stitch,
                "disable_comment": disable_comment,
                "brand_content_toggle": brand_content_toggle,
                "brand_organic_toggle": brand_organic_toggle,
            },
            "source_info": {
                "source": "PULL_FROM_URL",
                "video_url": video_url,
            },
        }

        init = self._post(self.INIT_URL, body)
        publish_id = (init.get("data") or {}).get("publish_id")
        if not publish_id:
            raise TikTokPublishingError(
                f"TikTok init returned no publish_id: {init}"
            )

        final = self._wait_for_status(publish_id)
        post_id = self._extract_public_post_id(final)
        permalink_url = (
            f"https://www.tiktok.com/@{self.account.username}/video/{post_id}"
            if post_id and self.account.username
            else ""
        )
        return {
            "platform_id": publish_id,
            "public_post_id": post_id,
            "permalink_url": permalink_url,
            "status_payload": final,
        }

    @staticmethod
    def _extract_public_post_id(status_block: dict[str, Any]) -> str:
        """Pull the public post id out of a status/fetch response.

        NOTE: the field name `publicaly_available_post_id` is misspelled
        on TikTok's side — that is the actual API contract (see
        https://developers.tiktok.com/doc/content-posting-api-reference-get-video-status).
        Do NOT "fix" it to `publicly_*`; that key does not exist and the
        integration will silently return empty permalinks.

        The field is documented as a list of strings but is missing or
        empty when the post hasn't yet been approved by TikTok moderation,
        or for inbox-only uploads pending user action.
        """
        value = status_block.get("publicaly_available_post_id")
        if isinstance(value, list):
            return str(value[0]) if value else ""
        if isinstance(value, (str, int)):
            return str(value)
        return ""

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    def _wait_for_status(self, publish_id: str) -> dict[str, Any]:
        deadline = time.monotonic() + self.STATUS_POLL_TIMEOUT
        while time.monotonic() < deadline:
            data = self._post(self.STATUS_URL, {"publish_id": publish_id})
            block = data.get("data") or {}
            status = block.get("status")
            if status in (
                "PUBLISH_COMPLETE",
                "SEND_TO_USER_INBOX",
                "PROCESSING_DOWNLOAD",  # transient
                "PROCESSING_UPLOAD",  # transient
            ):
                if status in ("PUBLISH_COMPLETE", "SEND_TO_USER_INBOX"):
                    return block
            if status in ("FAILED", "FAILED_WITH_ERROR"):
                fail_reason = block.get("fail_reason") or block
                raise TikTokPublishingError(
                    f"TikTok publish {publish_id} failed: {fail_reason}"
                )
            time.sleep(self.STATUS_POLL_INTERVAL)
        raise TikTokPublishingError(
            f"TikTok publish {publish_id} did not complete within timeout."
        )

    def _post(self, url: str, body: dict) -> dict[str, Any]:
        with httpx.Client(timeout=60.0) as client:
            r = client.post(
                url,
                json=body,
                headers={
                    "Authorization": f"Bearer {self.access_token}",
                    "Content-Type": "application/json",
                },
            )
        return self._raise_or_json(r, url)

    @staticmethod
    def _raise_or_json(resp: httpx.Response, op: str) -> dict[str, Any]:
        try:
            data = resp.json()
        except Exception as exc:
            raise TikTokPublishingError(
                f"TikTok {op}: non-JSON response (status {resp.status_code})"
            ) from exc

        err = (data.get("error") or {}) if isinstance(data, dict) else {}
        # TikTok success has error.code == "ok".
        if resp.status_code >= 400 or (
            err and err.get("code") not in ("ok", "", None, 0)
        ):
            msg = err.get("message") or str(data)[:300]
            logger.error("TikTok publish %s failed: %s", op, msg)
            raise TikTokPublishingError(f"TikTok {op}: {msg}")
        return data
