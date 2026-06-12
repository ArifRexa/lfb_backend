from django.db import models

MAX_SHOOTS_PER_WEEK = 3


class ConceptStatusChoices(models.TextChoices):
    RAW_IDEA = "raw_idea", "Raw idea"
    SCOPED = "scoped", "Scoped"
    PREVIEW_READY = "preview_ready", "Preview ready"
    SENT = "sent", "Sent to client"
    SELECTED = "selected", "Selected by client"
    REJECTED = "rejected", "Rejected by client"
    DEFERRED = "deferred", "Deferred by client"
    ARCHIVED = "archived", "Archived"
    CAPTURED = "captured", "Captured (shot completed)"
    DEPLOYED = "deployed", "Deployed"


class FormatChoices(models.TextChoices):
    REEL = "reel", "Reel"
    CAROUSEL = "carousel", "Carousel"
    STORY = "story", "Story"
    STATIC_GRID = "static_grid", "Static grid post"
    TIKTOK = "tiktok", "TikTok video"


class BatchStatusChoices(models.TextChoices):
    DRAFT = "draft", "Draft"
    SENT = "sent", "Sent to client"
    CLIENT_REVIEWING = "client_reviewing", "Client reviewing"
    FINALIZED = "finalized", "Finalized"
    REVISION_REQUESTED = "revision_requested", "Revision requested (Toyota tier)"


class ShootStatusChoices(models.TextChoices):
    SCHEDULED = "scheduled", "Scheduled"
    IN_PREP = "in_prep", "In prep"
    READY = "ready", "Ready to shoot"
    CAPTURED = "captured", "Captured"
    ASSETS_UPLOADED = "assets_uploaded", "Assets uploaded"
    COMPLETED = "completed", "Completed"
    CANCELLED = "cancelled", "Cancelled"


class ChecklistTypeChoices(models.TextChoices):
    SYSTEM = "system", "System-tracked"
    CLIENT_ACTION = "client_action", "Client action required"
    MANUAL = "manual", "Manual / optional"


class ItemStatusChoices(models.TextChoices):
    PENDING = "pending", "Pending"
    COMPLETED = "completed", "Complete"
    SKIPPED = "skipped", "Skipped"


class PlatformChoices(models.TextChoices):
    IG_REEL = "ig_reel", "Instagram Reel"
    IG_CAROUSEL = "ig_carousel", "Instagram Carousel"
    IG_STORY = "ig_story", "Instagram Story"
    IG_GRID = "ig_grid", "Instagram Grid Post"
    FB_POST = "fb_post", "Facebook Post"
    FB_STORY = "fb_story", "Facebook Story"
    TIKTOK = "tiktok", "TikTok"
    YT_SHORT = "yt_short", "YouTube Short"


class ContentStatusChoices(models.TextChoices):
    DRAFT = "draft", "Draft"
    SCHEDULED = "scheduled", "Scheduled"
    IN_PRODUCTION = "in_production", "In production"
    READY_TO_DEPLOY = "ready_to_deploy", "Ready to deploy"
    PENDING_CLIENT_REVIEW = (
        "pending_client_review",
        "Pending client review (Toyota tier)",
    )
    DEPLOYED = "deployed", "Deployed"


class RequestStatusChoices(models.TextChoices):
    PENDING = "pending", "Pending"
    APPROVED = "approved", "Approved"
    DECLINED = "declined", "Declined"


class BriefStatusChoices(models.TextChoices):
    QUEUED = "queued", "Queued"
    IN_PROGRESS = "in_progress", "In progress"
    REVIEW = "review", "Review"
    DELIVERED = "delivered", "Delivered"


class SocialProviderChoices(models.TextChoices):
    """Provider/network identity for connected accounts.

    Distinct from `PlatformChoices`, which enumerates post formats
    (e.g. ig_reel, ig_carousel). One provider can publish many post formats.
    """

    INSTAGRAM = "instagram", "Instagram"
    FACEBOOK = "facebook", "Facebook"
    TIKTOK = "tiktok", "TikTok"


PLATFORM_TO_PROVIDER = {
    PlatformChoices.IG_REEL: SocialProviderChoices.INSTAGRAM,
    PlatformChoices.IG_CAROUSEL: SocialProviderChoices.INSTAGRAM,
    PlatformChoices.IG_STORY: SocialProviderChoices.INSTAGRAM,
    PlatformChoices.IG_GRID: SocialProviderChoices.INSTAGRAM,
    PlatformChoices.FB_POST: SocialProviderChoices.FACEBOOK,
    PlatformChoices.FB_STORY: SocialProviderChoices.FACEBOOK,
    PlatformChoices.TIKTOK: SocialProviderChoices.TIKTOK,
}
