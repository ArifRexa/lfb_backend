from django.contrib import admin
from django.utils.html import format_html

from social.models import (
    ClientFeed,
    ClientSocialAccount,
    Concept,
    ConceptBatch,
    ContentItem,
    DateChangeRequest,
    MetaAccount,
    MetaPage,
    AdsPerformanceMetric,
    PerformanceMetric,
    PerformanceReport,
    Shoot,
    ShootChecklistItem,
    ShootConcept,
    ShootCrew,
    StaticDesignBrief,
    TikTokAccount,
)

MIXIN_READONLY = ("created_at", "updated_at", "created_by", "updated_by")


def _token_preview(obj, field_name: str, max_len: int = 50):
    value = getattr(obj, field_name, None)
    if not value:
        return "-"
    preview = value[:max_len] + "..." if len(value) > max_len else value
    return format_html(
        '<code style="background: #f4f4f4; padding: 5px; display: block;">{}</code>',
        preview,
    )


class ConceptInline(admin.TabularInline):
    model = Concept
    extra = 0
    fields = ("title", "status", "format", "ordering")
    show_change_link = True
    autocomplete_fields = ["proposed_by", "preview_asset", "final_asset"]


class ShootConceptInline(admin.TabularInline):
    model = ShootConcept
    extra = 0
    autocomplete_fields = ["concept"]


class ShootCrewInline(admin.TabularInline):
    model = ShootCrew
    extra = 0
    autocomplete_fields = ["user"]


class ShootChecklistItemInline(admin.TabularInline):
    model = ShootChecklistItem
    extra = 0
    fields = ("ordering", "item_type", "title", "status", "deadline")
    readonly_fields = ("pending_at", "completed_at", "skipped_at")


class MetaPageInline(admin.TabularInline):
    model = MetaPage
    extra = 0
    fields = (
        "page_name",
        "page_id",
        "category",
        "instagram_username",
        "instagram_business_account_id",
    )
    readonly_fields = fields


class PerformanceMetricInline(admin.TabularInline):
    model = PerformanceMetric
    extra = 0
    readonly_fields = ("captured_at",)
    fields = (
        "captured_at",
        "reach",
        "impressions",
        "engagement_count",
        "engagement_rate",
    )
    show_change_link = True


class DateChangeRequestInline(admin.TabularInline):
    model = DateChangeRequest
    extra = 0
    readonly_fields = ("pending_at", "approved_at", "declined_at")


@admin.register(Concept)
class ConceptAdmin(admin.ModelAdmin):
    list_display = ("id", "title", "client", "status", "format", "batch", "ordering", "updated_at")
    list_filter = ("status", "format", "is_active")
    search_fields = ("title", "description", "client__name", "client__email")
    list_select_related = ("client", "batch", "proposed_by")
    autocomplete_fields = ["client", "batch", "proposed_by", "preview_asset", "final_asset"]
    readonly_fields = (
        *MIXIN_READONLY,
        "raw_idea_at",
        "scoped_at",
        "preview_ready_at",
        "sent_at",
        "selected_at",
        "rejected_at",
        "deferred_at",
        "archived_at",
        "captured_at",
        "deployed_at",
    )


@admin.register(ConceptBatch)
class ConceptBatchAdmin(admin.ModelAdmin):
    list_display = ("id", "client", "week_of", "status", "deadline", "updated_at")
    list_filter = ("status", "week_of", "is_active")
    search_fields = ("client__name", "client__email")
    list_select_related = ("client",)
    autocomplete_fields = ["client"]
    inlines = [ConceptInline]
    readonly_fields = (
        *MIXIN_READONLY,
        "draft_at",
        "sent_at",
        "client_reviewing_at",
        "finalized_at",
        "revision_requested_at",
    )


@admin.register(Shoot)
class ShootAdmin(admin.ModelAdmin):
    list_display = ("id", "client", "date", "status", "location", "updated_at")
    list_filter = ("status", "date", "is_active")
    search_fields = ("client__name", "location", "location_address")
    list_select_related = ("client",)
    autocomplete_fields = ["client"]
    inlines = [ShootConceptInline, ShootCrewInline, ShootChecklistItemInline]
    readonly_fields = (
        *MIXIN_READONLY,
        "scheduled_at",
        "in_prep_at",
        "ready_at",
        "captured_at",
        "assets_uploaded_at",
        "completed_at",
        "cancelled_at",
    )


@admin.register(ShootConcept)
class ShootConceptAdmin(admin.ModelAdmin):
    list_display = ("id", "shoot", "concept")
    autocomplete_fields = ["shoot", "concept"]
    list_select_related = ("shoot", "concept")


@admin.register(ShootCrew)
class ShootCrewAdmin(admin.ModelAdmin):
    list_display = ("id", "shoot", "user", "role")
    search_fields = ("role", "user__email", "user__username", "shoot__client__name")
    autocomplete_fields = ["shoot", "user"]
    list_select_related = ("shoot", "user")


@admin.register(ShootChecklistItem)
class ShootChecklistItemAdmin(admin.ModelAdmin):
    list_display = ("id", "shoot", "ordering", "title", "item_type", "status")
    list_filter = ("status", "item_type", "is_active")
    search_fields = ("title", "shoot__client__name")
    autocomplete_fields = ["shoot"]
    list_select_related = ("shoot",)
    readonly_fields = (*MIXIN_READONLY, "pending_at", "completed_at", "skipped_at")


@admin.register(ContentItem)
class ContentItemAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "title",
        "client",
        "platform",
        "status",
        "scheduled_at",
        "owner",
    )
    list_filter = ("status", "platform", "is_active")
    search_fields = ("title", "client__name", "deployed_platform_id")
    list_select_related = ("client", "concept", "owner")
    autocomplete_fields = ["client", "concept", "owner"]
    inlines = [DateChangeRequestInline, PerformanceMetricInline]
    readonly_fields = (
        *MIXIN_READONLY,
        "draft_at",
        "scheduled_status_at",
        "in_production_at",
        "ready_to_deploy_at",
        "pending_client_review_at",
        "deployed_at",
    )


@admin.register(DateChangeRequest)
class DateChangeRequestAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "content_item",
        "status",
        "current_date",
        "requested_date",
        "requested_by",
    )
    list_filter = ("status", "is_active")
    search_fields = ("content_item__title", "requested_by_name")
    autocomplete_fields = ["content_item", "requested_by"]
    list_select_related = ("content_item", "requested_by")
    readonly_fields = (*MIXIN_READONLY, "pending_at", "approved_at", "declined_at")


@admin.register(AdsPerformanceMetric)
class AdsPerformanceMetricAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "client",
        "ad_account_id",
        "platform",
        "period_start",
        "period_end",
        "captured_at",
        "spend",
        "impressions",
        "reach",
    )
    list_filter = ("platform", "level", "captured_at")
    search_fields = ("client__name", "ad_account_id", "ad_account_name")
    autocomplete_fields = ["client", "meta_account"]
    list_select_related = ("client", "meta_account")
    readonly_fields = ("captured_at",)


@admin.register(PerformanceMetric)
class PerformanceMetricAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "content_item",
        "captured_at",
        "reach",
        "impressions",
        "engagement_rate",
    )
    list_filter = ("captured_at",)
    search_fields = ("content_item__title",)
    autocomplete_fields = ["content_item"]
    list_select_related = ("content_item",)


@admin.register(PerformanceReport)
class PerformanceReportAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "client",
        "period_type",
        "period_start",
        "period_end",
        "generated_at",
    )
    list_filter = ("period_type", "period_end")
    search_fields = ("client__name", "narrative")
    autocomplete_fields = ["client"]
    list_select_related = ("client",)
    readonly_fields = ("generated_at",)


@admin.register(StaticDesignBrief)
class StaticDesignBriefAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "title",
        "client",
        "status",
        "due_date",
        "assigned_to",
    )
    list_filter = ("status", "due_date", "is_active")
    search_fields = ("title", "client__name")
    autocomplete_fields = ["client", "parent_concept", "assigned_to", "requester"]
    list_select_related = ("client", "parent_concept", "assigned_to", "requester")
    readonly_fields = (
        *MIXIN_READONLY,
        "queued_at",
        "in_progress_at",
        "review_at",
        "delivered_at",
    )


@admin.register(ClientFeed)
class ClientFeedAdmin(admin.ModelAdmin):
    list_display = ("id", "client", "event_type", "title", "is_read", "created_at")
    list_filter = ("event_type", "is_read", "is_active")
    search_fields = ("title", "body", "client__name")
    autocomplete_fields = ["client"]
    list_select_related = ("client",)
    readonly_fields = MIXIN_READONLY


@admin.register(MetaAccount)
class MetaAccountAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "meta_user_name",
        "client",
        "meta_user_id",
        "token_expires_at",
        "last_synced_at",
        "is_active",
    )
    list_filter = ("is_active", "token_expires_at", "created_at")
    search_fields = (
        "meta_user_id",
        "meta_user_name",
        "client__name",
        "client__email",
    )
    autocomplete_fields = ["client", "connected_by"]
    list_select_related = ("client", "connected_by")
    inlines = [MetaPageInline]
    readonly_fields = (
        *MIXIN_READONLY,
        "meta_user_id",
        "access_token_preview",
        "last_synced_at",
    )
    fieldsets = (
        (
            "Account",
            {
                "fields": (
                    "client",
                    "connected_by",
                    "meta_user_id",
                    "meta_user_name",
                    "is_active",
                )
            },
        ),
        (
            "Authentication",
            {
                "fields": (
                    "access_token_preview",
                    "token_expires_at",
                    "scopes",
                ),
                "description": "Access token is encrypted and shown as a preview only.",
            },
        ),
        (
            "Metadata",
            {
                "fields": (*MIXIN_READONLY, "last_synced_at"),
                "classes": ("collapse",),
            },
        ),
    )

    @admin.display(description="Encrypted access token")
    def access_token_preview(self, obj):
        return _token_preview(obj, "access_token")


@admin.register(MetaPage)
class MetaPageAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "page_name",
        "account",
        "page_id",
        "instagram_username",
        "is_active",
    )
    list_filter = ("is_active", "category")
    search_fields = ("page_name", "page_id", "instagram_username", "account__meta_user_name")
    autocomplete_fields = ["account"]
    list_select_related = ("account", "account__client")
    readonly_fields = (*MIXIN_READONLY, "page_access_token_preview")

    @admin.display(description="Encrypted page access token")
    def page_access_token_preview(self, obj):
        return _token_preview(obj, "page_access_token")


@admin.register(TikTokAccount)
class TikTokAccountAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "username",
        "display_name",
        "client",
        "open_id",
        "access_token_expires_at",
        "is_active",
    )
    list_filter = ("is_active", "access_token_expires_at", "created_at")
    search_fields = (
        "open_id",
        "username",
        "display_name",
        "client__name",
        "client__email",
    )
    autocomplete_fields = ["client", "connected_by"]
    list_select_related = ("client", "connected_by")
    readonly_fields = (
        *MIXIN_READONLY,
        "open_id",
        "access_token_preview",
        "refresh_token_preview",
    )
    fieldsets = (
        (
            "Account",
            {
                "fields": (
                    "client",
                    "connected_by",
                    "open_id",
                    "union_id",
                    "display_name",
                    "username",
                    "avatar_url",
                    "is_active",
                )
            },
        ),
        (
            "Authentication",
            {
                "fields": (
                    "access_token_preview",
                    "refresh_token_preview",
                    "access_token_expires_at",
                    "refresh_token_expires_at",
                    "scopes",
                ),
                "description": "Tokens are encrypted and shown as previews only.",
            },
        ),
        (
            "Metadata",
            {
                "fields": MIXIN_READONLY,
                "classes": ("collapse",),
            },
        ),
    )

    @admin.display(description="Encrypted access token")
    def access_token_preview(self, obj):
        return _token_preview(obj, "access_token")

    @admin.display(description="Encrypted refresh token")
    def refresh_token_preview(self, obj):
        return _token_preview(obj, "refresh_token")


@admin.register(ClientSocialAccount)
class ClientSocialAccountAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "client",
        "provider",
        "meta_page",
        "tiktok_account",
        "is_default",
        "is_active",
    )
    list_filter = ("provider", "is_default", "is_active")
    search_fields = ("client__name",)
    autocomplete_fields = ["client", "meta_page", "tiktok_account"]
    list_select_related = ("client", "meta_page", "tiktok_account")
    readonly_fields = MIXIN_READONLY
