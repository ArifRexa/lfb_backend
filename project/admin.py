from django.contrib import admin

from library.admin import AssetInline
from project.constants import ProjectWorkTypeChoices
from project.models import (
    MerchandiseOrder,
    Project,
    ProjectAsset,
    ProjectProposal,
    ProjectStatusTracking,
    Task,
    TaskAsset,
    TaskComment,
    TaskRevision,
)
from project.views import SubTask

admin.site.register([TaskComment, TaskRevision, ProjectProposal])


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

    def formfield_for_choice_field(self, db_field, request, **kwargs):
        if db_field.name == "work_type":
            allowed = ProjectWorkTypeChoices.get_merchandise_order_choices()
            kwargs["choices"] = [(choice.value, choice.label) for choice in allowed]
        return super().formfield_for_choice_field(db_field, request, **kwargs)
