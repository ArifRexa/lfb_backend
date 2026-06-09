"""Publish ContentItems to Facebook Pages and Instagram Business accounts.

Mapping `ContentItem.platform` → routine:
    ig_reel      → publish_ig_video(media_type=REELS)
    ig_story     → publish_ig_video(media_type=STORIES) for video, image for image
    ig_grid      → publish_ig_image / publish_ig_video (media_type=FEED video)
    ig_carousel  → publish_ig_carousel (multi-step children + carousel container)
    fb_post      → publish_fb_post (photo, video, or text+link)
    fb_story     → publish_fb_story (image/video stories)

Returns a dict with `platform_id` and `permalink_url` that the caller writes
to `ContentItem.deployed_platform_id` and `ContentItem.deployed_asset_url`.
"""

from __future__ import annotations

import logging
import time
from typing import Any, Iterable

import httpx
from django.conf import settings

from social.constants import PlatformChoices
from social.models import MetaPage
from social.utils.encryption import decrypt_token

logger = logging.getLogger(__name__)


class MetaPublishingError(Exception):
    pass


class MetaPublishingService:
    """Stateless helper. Construct with the resolved MetaPage; call publish()."""

    # Container-finish polling. IG returns IN_PROGRESS → FINISHED transitions.
    CONTAINER_POLL_INTERVAL = 5.0  # seconds
    CONTAINER_POLL_TIMEOUT = 240.0  # 4 minutes

    def __init__(self, page: MetaPage):
        self.page = page
        self.page_token = decrypt_token(page.page_access_token)
        if not self.page_token:
            raise MetaPublishingError(
                f"Decrypted page token is empty for MetaPage {page.pk}."
            )

    # ------------------------------------------------------------------
    # Dispatcher
    # ------------------------------------------------------------------

    def publish(
        self,
        *,
        platform: str,
        media_urls: Iterable[str],
        caption: str = "",
        is_video: bool | None = None,
    ) -> dict[str, Any]:
        """Publish a ContentItem to FB or IG.

        Args:
            platform: a `PlatformChoices` value.
            media_urls: ordered list of publicly accessible asset URLs.
                For carousel, each URL becomes a slide.
            caption: post copy.
            is_video: hint for FB Story (auto-detected from URL extension if None).
        """
        urls = [u for u in media_urls if u]
        if not urls:
            raise MetaPublishingError("media_urls is empty.")

        first = urls[0]
        looks_video = self._looks_like_video(first) if is_video is None else is_video

        # ---- Instagram ----
        if platform == PlatformChoices.IG_REEL:
            self._require_ig()
            return self.publish_ig_video(
                video_url=first, caption=caption, media_type="REELS"
            )
        if platform == PlatformChoices.IG_STORY:
            self._require_ig()
            if looks_video:
                return self.publish_ig_video(
                    video_url=first, caption=caption, media_type="STORIES"
                )
            return self.publish_ig_image(
                image_url=first, caption=caption, media_type="STORIES"
            )
        if platform == PlatformChoices.IG_GRID:
            self._require_ig()
            if looks_video:
                return self.publish_ig_video(
                    video_url=first, caption=caption, media_type="VIDEO"
                )
            return self.publish_ig_image(image_url=first, caption=caption)
        if platform == PlatformChoices.IG_CAROUSEL:
            self._require_ig()
            return self.publish_ig_carousel(media_urls=urls, caption=caption)

        # ---- Facebook ----
        if platform == PlatformChoices.FB_POST:
            return self.publish_fb_post(
                media_url=first, caption=caption, is_video=looks_video
            )
        if platform == PlatformChoices.FB_STORY:
            return self.publish_fb_story(
                media_url=first, is_video=looks_video
            )

        raise MetaPublishingError(
            f"Platform {platform!r} is not handled by MetaPublishingService."
        )

    # ------------------------------------------------------------------
    # Instagram
    # ------------------------------------------------------------------

    def publish_ig_image(
        self, *, image_url: str, caption: str = "", media_type: str | None = None
    ) -> dict[str, Any]:
        ig_id = self.page.instagram_business_account_id
        body = {"image_url": image_url, "caption": caption}
        if media_type:
            body["media_type"] = media_type
        container = self._post(f"{ig_id}/media", body)
        creation_id = container["id"]
        self._wait_for_container(creation_id)
        published = self._post(
            f"{ig_id}/media_publish", {"creation_id": creation_id}
        )
        return self._ig_publish_result(published["id"])

    def publish_ig_video(
        self,
        *,
        video_url: str,
        caption: str = "",
        media_type: str = "VIDEO",
    ) -> dict[str, Any]:
        ig_id = self.page.instagram_business_account_id
        body = {
            "video_url": video_url,
            "caption": caption,
            "media_type": media_type,
        }
        container = self._post(f"{ig_id}/media", body)
        creation_id = container["id"]
        self._wait_for_container(creation_id)
        published = self._post(
            f"{ig_id}/media_publish", {"creation_id": creation_id}
        )
        return self._ig_publish_result(published["id"])

    def publish_ig_carousel(
        self, *, media_urls: list[str], caption: str = ""
    ) -> dict[str, Any]:
        ig_id = self.page.instagram_business_account_id
        if not 2 <= len(media_urls) <= 10:
            raise MetaPublishingError(
                "IG carousel requires 2-10 slides."
            )

        children_ids: list[str] = []
        for url in media_urls:
            is_video = self._looks_like_video(url)
            body = {"is_carousel_item": "true"}
            if is_video:
                body["media_type"] = "VIDEO"
                body["video_url"] = url
            else:
                body["image_url"] = url
            child = self._post(f"{ig_id}/media", body)
            child_id = child["id"]
            if is_video:
                self._wait_for_container(child_id)
            children_ids.append(child_id)

        carousel = self._post(
            f"{ig_id}/media",
            {
                "media_type": "CAROUSEL",
                "children": ",".join(children_ids),
                "caption": caption,
            },
        )
        self._wait_for_container(carousel["id"])
        published = self._post(
            f"{ig_id}/media_publish", {"creation_id": carousel["id"]}
        )
        return self._ig_publish_result(published["id"])

    # ------------------------------------------------------------------
    # Facebook
    # ------------------------------------------------------------------

    def publish_fb_post(
        self, *, media_url: str, caption: str = "", is_video: bool = False
    ) -> dict[str, Any]:
        page_id = self.page.page_id
        if is_video:
            data = self._post(
                f"{page_id}/videos",
                {"file_url": media_url, "description": caption},
            )
            video_id = data.get("id")
            return {
                "platform_id": video_id,
                "permalink_url": f"https://www.facebook.com/{page_id}/videos/{video_id}/",
            }
        data = self._post(
            f"{page_id}/photos",
            {"url": media_url, "caption": caption},
        )
        post_id = data.get("post_id") or data.get("id")
        return {
            "platform_id": post_id,
            "permalink_url": f"https://www.facebook.com/{post_id}",
        }

    def publish_fb_story(
        self, *, media_url: str, is_video: bool = False
    ) -> dict[str, Any]:
        """Facebook stories — two-phase upload, then `page_stories` publish."""
        page_id = self.page.page_id
        if is_video:
            init = self._post(
                f"{page_id}/video_stories",
                {"upload_phase": "start"},
            )
            upload_url = init["upload_url"]
            video_id = init["video_id"]
            with httpx.Client(timeout=120.0) as client:
                r = client.post(
                    upload_url,
                    headers={"file_url": media_url},
                )
                r.raise_for_status()
            published = self._post(
                f"{page_id}/video_stories",
                {"upload_phase": "finish", "video_id": video_id},
            )
            return {
                "platform_id": published.get("post_id") or video_id,
                "permalink_url": "",
            }
        init = self._post(
            f"{page_id}/photo_stories",
            {"upload_phase": "start"},
        )
        upload_url = init["upload_url"]
        photo_id = init["photo_id"]
        with httpx.Client(timeout=60.0) as client:
            r = client.post(upload_url, headers={"file_url": media_url})
            r.raise_for_status()
        published = self._post(
            f"{page_id}/photo_stories",
            {"upload_phase": "finish", "photo_id": photo_id},
        )
        return {
            "platform_id": published.get("post_id") or photo_id,
            "permalink_url": "",
        }

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _require_ig(self):
        if not self.page.instagram_business_account_id:
            raise MetaPublishingError(
                f"MetaPage {self.page.pk} has no linked Instagram business account."
            )

    def _wait_for_container(self, creation_id: str) -> None:
        """Block until IG reports the container is FINISHED."""
        deadline = time.monotonic() + self.CONTAINER_POLL_TIMEOUT
        while time.monotonic() < deadline:
            data = self._get(creation_id, params={"fields": "status_code"})
            code = data.get("status_code")
            if code == "FINISHED":
                return
            if code in ("ERROR", "EXPIRED"):
                raise MetaPublishingError(
                    f"IG container {creation_id} failed: {code}"
                )
            time.sleep(self.CONTAINER_POLL_INTERVAL)
        raise MetaPublishingError(
            f"IG container {creation_id} did not finish within timeout."
        )

    def _ig_publish_result(self, media_id: str) -> dict[str, Any]:
        data = self._get(media_id, params={"fields": "permalink"})
        return {
            "platform_id": media_id,
            "permalink_url": data.get("permalink", ""),
        }

    @staticmethod
    def _looks_like_video(url: str) -> bool:
        u = (url or "").lower().split("?", 1)[0]
        return any(
            u.endswith(ext)
            for ext in (".mp4", ".mov", ".m4v", ".webm", ".avi", ".mkv")
        )

    # ---- low-level Graph API ----

    def _graph_url(self, path: str) -> str:
        version = getattr(settings, "META_GRAPH_API_VERSION", "v21.0")
        return f"https://graph.facebook.com/{version}/{path.lstrip('/')}"

    def _post(self, path: str, body: dict) -> dict[str, Any]:
        params = {"access_token": self.page_token}
        with httpx.Client(timeout=60.0) as client:
            r = client.post(self._graph_url(path), params=params, data=body)
        return self._raise_or_json(r, f"POST {path}")

    def _get(self, path: str, params: dict | None = None) -> dict[str, Any]:
        full_params = {"access_token": self.page_token, **(params or {})}
        with httpx.Client(timeout=60.0) as client:
            r = client.get(self._graph_url(path), params=full_params)
        return self._raise_or_json(r, f"GET {path}")

    @staticmethod
    def _raise_or_json(resp: httpx.Response, op: str) -> dict[str, Any]:
        try:
            data = resp.json()
        except Exception as exc:
            raise MetaPublishingError(
                f"Meta {op}: non-JSON response (status {resp.status_code})"
            ) from exc
        if resp.status_code >= 400 or "error" in data:
            err = data.get("error", {}) if isinstance(data, dict) else {}
            msg = err.get("message") or str(data)[:300]
            logger.error("Meta publish %s failed: %s", op, msg)
            raise MetaPublishingError(f"Meta {op}: {msg}")
        return data
