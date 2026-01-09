from django.contrib import admin
from django.contrib.contenttypes.admin import GenericTabularInline
from django.utils.html import format_html

from library.models import Asset, DesignAsset



class AssetInline(GenericTabularInline):
    model = Asset
    ct_field = "content_type"
    ct_fk_field = "object_id"

    extra = 0
    can_delete = False
    show_change_link = True

    readonly_fields = (
        "file_link",
        "asset_type",
        "file_type",
        "tags",
        "created_at",
    )

    fields = (
        "file_link",
        "asset_type",
        "file_type",
        "tags",
        "created_at",
    )

    def file_link(self, obj):
        if obj.file:
            return format_html(
                '<a href="{}" target="_blank">Download</a>',
                obj.file.url
            )
        return "-"

    file_link.short_description = "File"


@admin.register(Asset)
class AssetAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "asset_type",
        "file_type",
        "created_at",
    )

    list_filter = (
        "asset_type",
        "file_type",
    )

    search_fields = (
        "id",
        "asset_type",
        "file_type",
        "details",
        "tags",
    )

    readonly_fields = (
        "created_at",
        "updated_at",
    )


@admin.register(DesignAsset)
class DesignAssetAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "created_at",
    )

    search_fields = (
        "id",
    )
