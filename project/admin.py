from django.contrib import admin

from library.admin import AssetInline
from project.models import Project, ProjectStatusTracking, Task
from project.views import SubTask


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


class ProjectStatusTrackingInline(admin.TabularInline):
    model = ProjectStatusTracking
    extra = 0
    readonly_fields = ["created_at", "created_by"]


@admin.register(Project)
class ProjectAdmin(admin.ModelAdmin):
    list_display = ("name", "client", "status", "start_date", "est_end_date")
    search_fields = ("name", "description")
    list_filter = ("client",)
    inlines = [
        AssetInline,
        TaskInline,
        ProjectStatusTrackingInline,
    ]


@admin.register(Task)  # Assuming Task is defined in project.models
class TaskAdmin(admin.ModelAdmin):
    search_fields = ("name",)
    inlines = [SubTaskInline]


@admin.register(SubTask)
class SubTaskAdmin(admin.ModelAdmin):
    pass
