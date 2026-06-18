from django.contrib import admin

from activity_log.models import ActivityLog


@admin.register(ActivityLog)
class ActivityLogAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "activity_type",
        "message",
        "actor",
        "content_type",
        "object_id",
        "created_at",
    )
    list_filter = ("activity_type", "content_type", "created_at")
    search_fields = ("message", "actor__email", "actor__name")
    readonly_fields = (
        "actor",
        "activity_type",
        "message",
        "content_type",
        "object_id",
        "metadata",
        "created_at",
        "updated_at",
        "created_by",
        "updated_by",
    )
