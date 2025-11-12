from django.contrib import admin

from library.admin import AssetInline
from project.models import (
    DecorationMethod,
    DeliveryMethod,
    MerchItem,
    MerchandiseOrder,
    Project,
    ProjectAsset,
    ProjectProposal,
    ProjectStatusTracking,
    Task,
    TaskAsset,
    TaskComment,
    TaskRevision,
    WorkType,
)
from project.models.catalog import MerchCategory, MerchSizeOption
from project.views import SubTask

admin.site.register(
    [
        TaskComment,
        TaskRevision,
        ProjectProposal,
        WorkType,
        MerchItem,
        MerchCategory,
        MerchSizeOption,
        DeliveryMethod,
    ]
)


class TaskInline(admin.StackedInline):
    model = Task
    extra = 0
    autocomplete_fields = ["project"]


class SubTaskInline(admin.StackedInline):
    model = SubTask
    extra = 0
    autocomplete_fields = ["parent"]
    fk_name = "parent"
    readonly_fields = ["project"]


class TaskAssetInline(admin.TabularInline):
    model = TaskAsset
    extra = 0


class ProjectAssetInline(admin.TabularInline):
    model = ProjectAsset
    extra = 0


class ProjectStatusTrackingInline(admin.TabularInline):
    model = ProjectStatusTracking
    extra = 0
    readonly_fields = ["created_at", "created_by"]


class TaskRevisionInline(admin.StackedInline):
    model = TaskRevision
    extra = 0
    fk_name = "parent_version"


@admin.register(Project)
class ProjectAdmin(admin.ModelAdmin):
    list_display = ("name", "client", "status", "start_date", "est_end_date")
    search_fields = ("name", "description")
    list_filter = ("client",)
    inlines = [
        AssetInline,
        TaskInline,
        ProjectAssetInline,
        ProjectStatusTrackingInline,
    ]


@admin.register(Task)  # Assuming Task is defined in project.models
class TaskAdmin(admin.ModelAdmin):
    search_fields = ("name",)
    inlines = [SubTaskInline, TaskAssetInline, TaskRevisionInline]
    list_filter = ["status"]


@admin.register(SubTask)
class SubTaskAdmin(admin.ModelAdmin):
    pass


@admin.register(MerchandiseOrder)
class MerchandiseOrderAdmin(admin.ModelAdmin):
    fields = (
        "client",
        "name",
        "description",
        "start_date",
        "est_end_date",
        "work_type",
        "merch_item",
        "complexity",
        "status",
        "quantity",
        "decoration_method",
        "sizes",
        "delivery_method",
        "ship_to_name",
        "ship_to_address",
        "desired_due_date",
    )

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == "work_type":
            kwargs["queryset"] = WorkType.objects.filter(
                category=WorkType.Category.MERCHANDISE
            )
        elif db_field.name == "merch_item":
            kwargs["queryset"] = MerchItem.objects.filter(
                default_work_type__category=WorkType.Category.MERCHANDISE
            ).select_related("category")
        elif db_field.name == "decoration_method":
            kwargs["queryset"] = DecorationMethod.objects.order_by("name")
        elif db_field.name == "delivery_method":
            kwargs["queryset"] = DeliveryMethod.objects.order_by("-is_default", "name")
        return super().formfield_for_foreignkey(db_field, request, **kwargs)
