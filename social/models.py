"""
apps/social/models.py

Paste this into your Django social app. Adjust imports for your project's
client and user app paths.

Assumptions:
- 'client' app has 'Client' model with has_social_contract field, calendar_color, brand_kit JSON
- 'users' app has Scout's User model
"""

from django.contrib.contenttypes.fields import GenericForeignKey
from django.contrib.contenttypes.models import ContentType
from django.contrib.postgres.fields import ArrayField
from django.db import models
from app.utils.mixins.models import ModelMixin, StatusTimestampMixin

from .constants import (
    BatchStatusChoices,
    BriefStatusChoices,
    ChecklistTypeChoices,
    ConceptStatusChoices,
    ContentStatusChoices,
    FormatChoices,
    ItemStatusChoices,
    PlatformChoices,
    RequestStatusChoices,
    ShootStatusChoices,
    SocialProviderChoices,
)
# === Core models ===


class Concept(StatusTimestampMixin, ModelMixin):
    """An idea for content. Lives across multiple statuses from raw idea to deployed."""

    client = models.ForeignKey(
        "user.ClientUser",
        on_delete=models.PROTECT,
        related_name="social_concepts",
    )
    title = models.CharField(max_length=200)
    description = models.TextField()
    direction = models.TextField(blank=True)

    format = models.CharField(max_length=24, choices=FormatChoices.choices)
    platforms = ArrayField(
        models.CharField(max_length=24, choices=PlatformChoices.choices),
        default=list,
        blank=True,
    )
    themes = models.JSONField(default=list, blank=True, null=True)

    status = models.CharField(
        max_length=24,
        choices=ConceptStatusChoices.choices,
        default=ConceptStatusChoices.RAW_IDEA,
    )

    raw_idea_at = models.DateTimeField(auto_now_add=True, editable=False)
    scoped_at = models.DateTimeField(null=True, blank=True, editable=False)
    preview_ready_at = models.DateTimeField(null=True, blank=True, editable=False)
    sent_at = models.DateTimeField(null=True, blank=True, editable=False)
    selected_at = models.DateTimeField(null=True, blank=True, editable=False)
    rejected_at = models.DateTimeField(null=True, blank=True, editable=False)
    deferred_at = models.DateTimeField(null=True, blank=True, editable=False)
    archived_at = models.DateTimeField(null=True, blank=True, editable=False)
    captured_at = models.DateTimeField(null=True, blank=True, editable=False)
    deployed_at = models.DateTimeField(null=True, blank=True, editable=False)

    batch = models.ForeignKey(
        "ConceptBatch",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="concepts",
    )
    proposed_by = models.ForeignKey(
        "user.User",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="proposed_concepts",
    )

    preview_asset = models.ForeignKey(
        "library.Asset",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="preview_concepts",
    )
    final_asset = models.ForeignKey(
        "library.Asset",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="final_concepts",
    )

    client_comment = models.TextField(blank=True)
    ordering = models.IntegerField(default=0)

    class Meta:
        ordering = ["batch", "ordering", "-updated_at"]
        indexes = [
            models.Index(fields=["status", "client"]),
            models.Index(fields=["batch"]),
        ]

    def __str__(self):
        return f"{self.title} ({self.client.name})"


class ConceptBatch(StatusTimestampMixin, ModelMixin):
    """A weekly batch of concepts sent to a client for selection."""

    client = models.ForeignKey("user.ClientUser", on_delete=models.PROTECT)
    week_of = models.DateField(
        null=True,
        blank=True,
    )
    deadline = models.DateTimeField(
        null=True,
        blank=True,
    )
    status = models.CharField(
        max_length=24,
        choices=BatchStatusChoices.choices,
        default=BatchStatusChoices.DRAFT,
    )

    draft_at = models.DateTimeField(auto_now_add=True, editable=False)
    sent_at = models.DateTimeField(null=True, blank=True, editable=False)
    client_reviewing_at = models.DateTimeField(null=True, blank=True, editable=False)
    finalized_at = models.DateTimeField(null=True, blank=True, editable=False)
    revision_requested_at = models.DateTimeField(null=True, blank=True, editable=False)

    class Meta:
        ordering = ["-week_of"]
        unique_together = [("client", "week_of")]

    def __str__(self):
        return f"{self.client.name} batch for week of {self.week_of}"


class Shoot(StatusTimestampMixin, ModelMixin):
    """A scheduled capture session."""

    client = models.ForeignKey(
        "user.ClientUser", on_delete=models.PROTECT, related_name="shoots"
    )
    date = models.DateField()
    start_time = models.TimeField()
    end_time = models.TimeField()
    location = models.CharField(max_length=200)
    location_address = models.CharField(max_length=400, blank=True)

    concepts = models.ManyToManyField(
        Concept, related_name="shoots", through="ShootConcept"
    )
    status = models.CharField(
        max_length=24,
        choices=ShootStatusChoices.choices,
        default=ShootStatusChoices.SCHEDULED,
    )

    scheduled_at = models.DateTimeField(auto_now_add=True, editable=False)
    in_prep_at = models.DateTimeField(null=True, blank=True, editable=False)
    ready_at = models.DateTimeField(null=True, blank=True, editable=False)
    captured_at = models.DateTimeField(null=True, blank=True, editable=False)
    assets_uploaded_at = models.DateTimeField(null=True, blank=True, editable=False)
    completed_at = models.DateTimeField(null=True, blank=True, editable=False)
    cancelled_at = models.DateTimeField(null=True, blank=True, editable=False)

    class Meta:
        ordering = ["-date"]

    # def save(self, *args, **kwargs):
    #     """On first save, auto-generate the default checklist items."""
    #     is_new = self.pk is None
    #     super().save(*args, **kwargs)

    #    if is_new:
    #        self._auto_generate_checklist()

    def _auto_generate_checklist(self):
        """Populate the default 6 (or 7 for Murphy) checklist items."""
        is_toyota_tier = self.client.name.lower().startswith("murphy")

        defaults = [
            (1, "system", "Confirm shoot date and location", None),
            (2, "system", "Approve shot list", None),
            (3, "client_action", "Block off store during shoot hours", None),
            (4, "client_action", "Sign model + location release form", None),
            (5, "system", "Trainer shirts on-site (product)", None),
            (6, "manual", "Optional - on-camera staff appearance", None),
        ]
        if is_toyota_tier:
            defaults.append(
                (7, "manual", "Provide context doc for caption writing", None)
            )

        for order, item_type, title, deadline in defaults:
            ShootChecklistItem.objects.create(
                shoot=self,
                ordering=order,
                item_type=item_type,
                title=title,
                status="pending",
                deadline=deadline,
            )


class ShootConcept(ModelMixin):
    concept = models.ForeignKey(Concept, on_delete=models.CASCADE)
    shoot = models.ForeignKey(Shoot, on_delete=models.CASCADE)


class ShootCrew(models.Model):
    """Through-table for Shoot crew assignments (role per user)."""

    shoot = models.ForeignKey(Shoot, on_delete=models.CASCADE, related_name="crew")
    user = models.ForeignKey(
        "user.User", on_delete=models.CASCADE, related_name="social_shoots"
    )
    role = models.CharField(max_length=64)

    class Meta:
        unique_together = [("shoot", "user")]

    def __str__(self):
        return f"{self.user} as {self.role} on shoot {self.shoot.pk}"


class ShootChecklistItem(StatusTimestampMixin, ModelMixin):
    """Pre-production tasks per shoot."""

    shoot = models.ForeignKey(
        Shoot, on_delete=models.CASCADE, related_name="checklist_items"
    )
    ordering = models.IntegerField()
    item_type = models.CharField(max_length=24, choices=ChecklistTypeChoices.choices)
    title = models.CharField(max_length=200)
    description = models.TextField(blank=True, default="")
    status = models.CharField(
        max_length=16,
        choices=ItemStatusChoices.choices,
        default=ItemStatusChoices.PENDING,
    )
    deadline = models.DateTimeField(null=True, blank=True)
    docusign_envelope_id = models.CharField(max_length=128, blank=True)

    pending_at = models.DateTimeField(auto_now_add=True, editable=False)
    completed_at = models.DateTimeField(null=True, blank=True, editable=False)
    skipped_at = models.DateTimeField(null=True, blank=True, editable=False)

    class Meta:
        ordering = ["shoot", "ordering"]

    def __str__(self):
        return f"{self.title} ({self.status})"


class ContentItem(StatusTimestampMixin, ModelMixin):
    """A specific piece of content scheduled for deployment."""

    STATUS_TIMESTAMP_FIELD_MAP = {"scheduled": "scheduled_status_at"}

    client = models.ForeignKey(
        "user.ClientUser", on_delete=models.PROTECT, related_name="content_items"
    )
    concept = models.ForeignKey(
        Concept, on_delete=models.PROTECT, related_name="content_items"
    )
    title = models.CharField(max_length=200)
    platform = models.CharField(max_length=24, choices=PlatformChoices.choices)
    scheduled_at = models.DateTimeField()

    owner = models.ForeignKey(
        "user.User",
        on_delete=models.PROTECT,
        related_name="owned_content_items",
    )

    status = models.CharField(
        max_length=24,
        choices=ContentStatusChoices.choices,
        default=ContentStatusChoices.DRAFT,
    )

    draft_at = models.DateTimeField(auto_now_add=True, editable=False)
    scheduled_status_at = models.DateTimeField(null=True, blank=True, editable=False)
    in_production_at = models.DateTimeField(null=True, blank=True, editable=False)
    ready_to_deploy_at = models.DateTimeField(null=True, blank=True, editable=False)
    pending_client_review_at = models.DateTimeField(
        null=True, blank=True, editable=False
    )
    deployed_at = models.DateTimeField(null=True, blank=True, editable=False)
    deployed_asset_url = models.URLField(blank=True)
    deployed_platform_id = models.CharField(max_length=128, blank=True)
    deliverable_asset_url = models.URLField(
        blank=True
    )  # from Mariel's static design briefs

    class Meta:
        ordering = ["scheduled_at"]
        indexes = [
            models.Index(fields=["status", "client"]),
            models.Index(fields=["scheduled_at"]),
        ]

    def __str__(self):
        return f"{self.title} ({self.client.name}, {self.platform})"


class DateChangeRequest(StatusTimestampMixin, ModelMixin):
    """A client-initiated request to move a ContentItem's date."""

    content_item = models.ForeignKey(
        ContentItem, on_delete=models.CASCADE, related_name="date_change_requests"
    )
    requested_by = models.ForeignKey(
        "user.User",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
    )
    requested_by_name = models.CharField(max_length=200, blank=True)

    current_date = models.DateField()
    requested_date = models.DateField()
    reason = models.TextField(blank=True)

    status = models.CharField(
        max_length=16,
        choices=RequestStatusChoices.choices,
        default=RequestStatusChoices.PENDING,
    )

    pending_at = models.DateTimeField(auto_now_add=True, editable=False)
    approved_at = models.DateTimeField(null=True, blank=True, editable=False)
    declined_at = models.DateTimeField(null=True, blank=True, editable=False)
    decision_comment = models.TextField(blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"Change {self.content_item} from {self.current_date} to {self.requested_date}"


class PerformanceMetric(models.Model):
    """A single snapshot: one metric capture, one item, one timestamp."""

    content_item = models.ForeignKey(
        ContentItem, on_delete=models.CASCADE, related_name="metrics"
    )
    captured_at = models.DateTimeField()

    reach = models.IntegerField(default=0)
    impressions = models.IntegerField(default=0)
    engagement_count = models.IntegerField(default=0)
    engagement_rate = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    saves = models.IntegerField(default=0)
    shares = models.IntegerField(default=0)
    comments = models.IntegerField(default=0)

    raw_payload = models.JSONField(
        default=dict
    )  # full platform API response for debugging

    class Meta:
        ordering = ["-captured_at"]
        indexes = [
            models.Index(fields=["content_item", "captured_at"]),
        ]

    def __str__(self):
        return f"{self.content_item} @ {self.captured_at}"


class PerformanceReport(models.Model):
    """Pre-generated narrative report per client per period."""

    client = models.ForeignKey(
        "user.ClientUser", on_delete=models.PROTECT, related_name="performance_reports"
    )
    period_start = models.DateField()
    period_end = models.DateField()
    period_type = models.CharField(max_length=16, default="weekly")  # weekly | monthly

    narrative = models.TextField()
    strategic_insights = models.TextField(
        blank=True
    )  # only set for portfolio-level reports

    generated_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-period_end"]
        unique_together = [("client", "period_start", "period_end", "period_type")]

    def __str__(self):
        return f"{self.client.name} {self.period_type} {self.period_start} to {self.period_end}"


class AdsPerformanceMetric(models.Model):
    """Periodic snapshot of paid Meta ads performance for one ad account."""

    client = models.ForeignKey(
        "user.ClientUser",
        on_delete=models.CASCADE,
        related_name="ads_performance_metrics",
    )
    meta_account = models.ForeignKey(
        "MetaAccount",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="ads_metrics",
    )

    ad_account_id = models.CharField(max_length=32, db_index=True)
    ad_account_name = models.CharField(max_length=255, blank=True, default="")

    captured_at = models.DateTimeField()
    period_start = models.DateField()
    period_end = models.DateField()
    level = models.CharField(max_length=16, default="account")
    platform = models.CharField(
        max_length=32,
        blank=True,
        default="",
        help_text="Publisher platform filter; blank = all platforms.",
    )

    impressions = models.IntegerField(default=0)
    reach = models.IntegerField(default=0)
    spend = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    clicks = models.IntegerField(default=0)
    cpc = models.DecimalField(max_digits=12, decimal_places=4, default=0)
    cpm = models.DecimalField(max_digits=12, decimal_places=4, default=0)
    ctr = models.DecimalField(max_digits=8, decimal_places=4, default=0)
    frequency = models.DecimalField(max_digits=8, decimal_places=4, default=0)
    inline_link_clicks = models.IntegerField(default=0)

    prior_period_start = models.DateField(null=True, blank=True)
    prior_period_end = models.DateField(null=True, blank=True)
    prior_impressions = models.IntegerField(default=0)
    prior_reach = models.IntegerField(default=0)
    prior_spend = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    prior_clicks = models.IntegerField(default=0)

    raw_payload = models.JSONField(default=dict)

    class Meta:
        ordering = ["-captured_at"]
        indexes = [
            models.Index(fields=["client", "ad_account_id", "captured_at"]),
            models.Index(
                fields=[
                    "client",
                    "ad_account_id",
                    "level",
                    "platform",
                    "period_start",
                    "period_end",
                ]
            ),
        ]

    def __str__(self):
        platform = self.platform or "all"
        return (
            f"{self.client_id} {self.ad_account_id} ({platform}) "
            f"{self.period_start}–{self.period_end} @ {self.captured_at}"
        )


class StaticDesignBrief(StatusTimestampMixin, ModelMixin):
    """Mariel's task surface."""

    parent_concept = models.ForeignKey(
        Concept,
        on_delete=models.PROTECT,
        related_name="design_briefs",
        null=True,
        blank=True,  # null allowed for manual ad/print briefs
    )
    client = models.ForeignKey("user.ClientUser", on_delete=models.PROTECT)
    title = models.CharField(max_length=200)
    deliverable_spec = models.TextField()
    direction = models.TextField()

    due_date = models.DateField()
    deploy_date = models.DateField(
        null=True, blank=True
    )  # tied to ContentItem.scheduled_at

    assigned_to = models.ForeignKey(
        "user.User",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="assigned_design_briefs",
    )
    requester = models.ForeignKey(
        "user.User",
        on_delete=models.PROTECT,
        related_name="requested_design_briefs",
    )

    status = models.CharField(
        max_length=16,
        choices=BriefStatusChoices.choices,
        default=BriefStatusChoices.QUEUED,
    )

    queued_at = models.DateTimeField(auto_now_add=True, editable=False)
    in_progress_at = models.DateTimeField(null=True, blank=True, editable=False)
    review_at = models.DateTimeField(null=True, blank=True, editable=False)
    delivered_at = models.DateTimeField(null=True, blank=True, editable=False)

    final_asset_url = models.URLField(blank=True)
    revision_history = models.JSONField(default=list)  # list of {at, by, comment}

    class Meta:
        ordering = ["due_date"]
        indexes = [
            models.Index(fields=["status", "assigned_to"]),
        ]

    def __str__(self):
        return f"{self.title} - {self.client.name} ({self.status})"


class ClientFeed(ModelMixin):
    """Surface for the portal 'From LFB' stream — captures client-visible events."""

    client = models.ForeignKey(
        "user.ClientUser", on_delete=models.CASCADE, related_name="feed_entries"
    )
    event_type = models.CharField(max_length=64)
    title = models.CharField(max_length=200)
    body = models.TextField(blank=True)

    content_type = models.ForeignKey(
        ContentType,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="+",
    )
    object_id = models.PositiveIntegerField(null=True, blank=True)
    related_object = GenericForeignKey("content_type", "object_id")

    is_read = models.BooleanField(default=False)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["client", "is_read"]),
            models.Index(fields=["content_type", "object_id"]),
        ]

    def __str__(self):
        return f"[{self.event_type}] {self.title}"


# === Connected social accounts (Meta + TikTok OAuth installations) ===
#
# These models persist a client's third-party platform connections so
# publishing and metrics ingestion know which token/page/account to use.
#
# Token fields hold Fernet-encrypted strings; encryption happens at the
# service layer (mirrors integration.SlackAccount). Never read these fields
# directly — go through the service that calls decrypt_token().


class MetaAccount(ModelMixin):
    """One Meta (Facebook) OAuth installation, owned by a client.

    A Meta installation grants access to one or more Facebook Pages
    (see `MetaPage`). Instagram Business publishing flows through the
    same installation via a page's linked IG business account.
    """

    client = models.ForeignKey(
        "user.ClientUser",
        on_delete=models.PROTECT,
        related_name="meta_accounts",
        help_text="Client that owns this Meta connection.",
    )
    connected_by = models.ForeignKey(
        "user.User",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="connected_meta_accounts",
        help_text="LFB user who initiated the OAuth flow (for audit).",
    )

    meta_user_id = models.CharField(
        max_length=64,
        help_text="Facebook user id returned by Graph API /me.",
    )
    meta_user_name = models.CharField(max_length=255, blank=True, default="")

    access_token = models.TextField(
        help_text="Encrypted long-lived user access token (~60 day TTL).",
    )
    token_expires_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="When the user access token expires.",
    )
    scopes = ArrayField(
        models.CharField(max_length=64),
        default=list,
        blank=True,
        help_text="Granted OAuth scopes, e.g. instagram_content_publish.",
    )

    last_synced_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="Last time pages/IG accounts were re-fetched.",
    )

    class Meta:
        db_table = "social_meta_accounts"
        verbose_name = "Meta Account"
        verbose_name_plural = "Meta Accounts"
        unique_together = [("client", "meta_user_id")]
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["client", "is_active"]),
            models.Index(fields=["meta_user_id"]),
        ]

    def __str__(self):
        return f"Meta:{self.meta_user_name or self.meta_user_id} ({self.client.name})"


class MetaPage(ModelMixin):
    """A Facebook Page (and optional linked IG business account).

    Page access tokens are derived from the parent `MetaAccount`'s user
    token and are what we actually use to publish + read insights.
    Page tokens do not expire as long as the user token stays valid.
    """

    account = models.ForeignKey(
        MetaAccount,
        on_delete=models.CASCADE,
        related_name="pages",
    )

    page_id = models.CharField(
        max_length=64,
        db_index=True,
        help_text="Facebook Page id.",
    )
    page_name = models.CharField(max_length=255)
    category = models.CharField(max_length=128, blank=True, default="")

    page_access_token = models.TextField(
        help_text="Encrypted page access token used for publishing + insights.",
    )

    instagram_business_account_id = models.CharField(
        max_length=64,
        blank=True,
        default="",
        help_text="IG Business account id attached to this Page, if any.",
    )
    instagram_username = models.CharField(
        max_length=128,
        blank=True,
        default="",
        help_text="@handle of the linked IG business account.",
    )

    class Meta:
        db_table = "social_meta_pages"
        verbose_name = "Meta Page"
        verbose_name_plural = "Meta Pages"
        unique_together = [("account", "page_id")]
        ordering = ["page_name"]
        indexes = [
            models.Index(fields=["account", "page_id"]),
            models.Index(fields=["instagram_business_account_id"]),
        ]

    def __str__(self):
        ig = f" / @{self.instagram_username}" if self.instagram_username else ""
        return f"FB:{self.page_name}{ig}"

    @property
    def has_instagram(self) -> bool:
        return bool(self.instagram_business_account_id)


class TikTokAccount(ModelMixin):
    """One TikTok OAuth installation, owned by a client.

    TikTok access tokens are short-lived (~24h); refresh tokens last ~1 year
    on a sliding window. The service layer is responsible for refresh.
    """

    client = models.ForeignKey(
        "user.ClientUser",
        on_delete=models.PROTECT,
        related_name="tiktok_accounts",
        help_text="Client that owns this TikTok connection.",
    )
    connected_by = models.ForeignKey(
        "user.User",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="connected_tiktok_accounts",
        help_text="LFB user who initiated the OAuth flow (for audit).",
    )

    open_id = models.CharField(
        max_length=128,
        help_text="TikTok per-app user identifier.",
    )
    union_id = models.CharField(
        max_length=128,
        blank=True,
        default="",
        help_text="TikTok cross-app user identifier (when available).",
    )
    display_name = models.CharField(max_length=255, blank=True, default="")
    username = models.CharField(
        max_length=128,
        blank=True,
        default="",
        help_text="TikTok @handle.",
    )
    avatar_url = models.URLField(blank=True, default="")

    access_token = models.TextField(
        help_text="Encrypted access token (~24h TTL).",
    )
    refresh_token = models.TextField(
        help_text="Encrypted refresh token (~1 year sliding TTL).",
    )
    access_token_expires_at = models.DateTimeField(null=True, blank=True)
    refresh_token_expires_at = models.DateTimeField(null=True, blank=True)

    scopes = ArrayField(
        models.CharField(max_length=64),
        default=list,
        blank=True,
        help_text="Granted OAuth scopes, e.g. video.publish.",
    )

    class Meta:
        db_table = "social_tiktok_accounts"
        verbose_name = "TikTok Account"
        verbose_name_plural = "TikTok Accounts"
        unique_together = [("client", "open_id")]
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["client", "is_active"]),
            models.Index(fields=["open_id"]),
        ]

    def __str__(self):
        handle = f"@{self.username}" if self.username else self.open_id
        return f"TikTok:{handle} ({self.client.name})"


class ClientSocialAccount(ModelMixin):
    """Per-client selection of which Meta page / TikTok account to publish to.

    A client may have multiple `MetaAccount` or `MetaPage` rows authorized
    (e.g. an agency manages several brand pages). This linker is the
    publishing engine's lookup: "for this client on this provider, use
    THIS page / THIS tiktok account."

    Exactly one of (`meta_page`, `tiktok_account`) must be set, and it must
    match `provider`. Enforced in `clean()`.
    """

    client = models.ForeignKey(
        "user.ClientUser",
        on_delete=models.CASCADE,
        related_name="social_accounts",
    )
    provider = models.CharField(
        max_length=16,
        choices=SocialProviderChoices.choices,
        help_text="Which network this link is for.",
    )

    meta_page = models.ForeignKey(
        MetaPage,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="client_links",
        help_text="Set for provider=facebook or provider=instagram.",
    )
    tiktok_account = models.ForeignKey(
        TikTokAccount,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="client_links",
        help_text="Set for provider=tiktok.",
    )

    is_default = models.BooleanField(
        default=True,
        help_text="Default link to use for this (client, provider).",
    )

    class Meta:
        db_table = "social_client_social_accounts"
        verbose_name = "Client Social Account"
        verbose_name_plural = "Client Social Accounts"
        ordering = ["client", "provider"]
        indexes = [
            models.Index(fields=["client", "provider"]),
            models.Index(fields=["client", "provider", "is_default"]),
        ]
        constraints = [
            # At most one default link per (client, provider, is_active=True).
            models.UniqueConstraint(
                fields=["client", "provider"],
                condition=models.Q(is_default=True, is_active=True),
                name="uniq_default_client_social_per_provider",
            ),
            # Exactly one provider FK must be populated.
            models.CheckConstraint(
                name="exactly_one_provider_fk",
                condition=(
                    models.Q(meta_page__isnull=False, tiktok_account__isnull=True)
                    | models.Q(meta_page__isnull=True, tiktok_account__isnull=False)
                ),
            ),
            # The populated FK must match the provider string.
            models.CheckConstraint(
                name="provider_matches_fk",
                condition=(
                    (
                        models.Q(
                            provider__in=[
                                SocialProviderChoices.FACEBOOK,
                                SocialProviderChoices.INSTAGRAM,
                            ]
                        )
                        & models.Q(meta_page__isnull=False)
                    )
                    | (
                        models.Q(provider=SocialProviderChoices.TIKTOK)
                        & models.Q(tiktok_account__isnull=False)
                    )
                ),
            ),
        ]

    def __str__(self):
        target = self.meta_page or self.tiktok_account
        return f"{self.client.name} → {self.provider}: {target}"

    def clean(self):
        super().clean()
        from django.core.exceptions import ValidationError

        meta_set = self.meta_page_id is not None
        tiktok_set = self.tiktok_account_id is not None

        if meta_set == tiktok_set:
            raise ValidationError("Set exactly one of meta_page or tiktok_account.")

        if self.provider in (
            SocialProviderChoices.FACEBOOK,
            SocialProviderChoices.INSTAGRAM,
        ):
            if not meta_set:
                raise ValidationError(f"provider={self.provider} requires meta_page.")
            if (
                self.provider == SocialProviderChoices.INSTAGRAM
                and self.meta_page
                and not self.meta_page.has_instagram
            ):
                raise ValidationError(
                    "Selected Meta page has no linked Instagram business account."
                )
        elif self.provider == SocialProviderChoices.TIKTOK:
            if not tiktok_set:
                raise ValidationError("provider=tiktok requires tiktok_account.")
