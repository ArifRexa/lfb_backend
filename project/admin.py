from django.contrib import admin
from django.contrib.contenttypes.admin import GenericTabularInline
from django.urls import reverse
from django.utils.html import format_html

from library.admin import AssetInline
from library.models import Asset
from project.models import (
    DecorationMethod,
    MerchItem,
    MerchandiseOrder,
    Project,
    ProjectAsset,
    ProjectMerchItem,
    ProjectProposal,
    ProjectStatusTracking,
    Task,
    TaskAsset,
    TaskComment,
    TaskRevision,
    WorkType,
)
from project.models import SubTask
from project.models.catalog import DeliveryMethod, MerchItemBrandSuggestion
from project.models.task import (
    Section,
    TaskRecurrence,
    TaskStatusTracking,
    TaskTaggedObject,
    TimeTracker,
)

admin.site.register(
    [
        TaskComment,
        TaskRevision,
        ProjectProposal,
        WorkType,
        MerchItem,
        DecorationMethod,
        MerchItemBrandSuggestion,
        DeliveryMethod,
    ]
)


@admin.register(TaskRecurrence)
class TaskRecurrenceAdmin(admin.ModelAdmin):
    list_display = [
        "id",
        "template_task",
        "frequency",
        "status",
        "starts_at",
        "ends_at",
        "next_occurrence_at",
        "count_generated",
    ]
    list_filter = ["frequency", "status"]
    autocomplete_fields = ["template_task"]
    search_fields = ["template_task__name"]


class TaskTaggedObjectInline(admin.TabularInline):
    model = TaskTaggedObject
    extra = 0


class TaskInline(admin.TabularInline):
    """Limited inline for tasks - use Task admin for full management"""

    model = Task
    extra = 0
    max_num = 10  # Limit to 10 tasks shown inline
    autocomplete_fields = ["assignee", "assigned_by"]
    readonly_fields = ["project", "status", "created_at"]
    fields = ["name", "assignee", "status", "due_at", "priority"]
    show_change_link = True  # Add link to edit in full Task admin

    def get_queryset(self, request):
        """Optimize queryset with select_related"""
        qs = super().get_queryset(request)
        return qs.select_related("assignee", "assigned_by").filter(parent__isnull=True)


class SubTaskInline(admin.TabularInline):
    """Limited inline for subtasks"""

    model = SubTask
    extra = 0
    max_num = 5  # Limit to 5 subtasks shown inline
    autocomplete_fields = ["parent", "assignee"]
    fk_name = "parent"
    readonly_fields = ["project", "status"]
    fields = ["name", "assignee", "status", "due_at"]
    show_change_link = True

    def get_queryset(self, request):
        """Optimize queryset"""
        qs = super().get_queryset(request)
        return qs.select_related("assignee", "parent")


@admin.register(Section)
class SectionAdmin(admin.ModelAdmin):
    list_display = ("name", "project", "priority")
    autocomplete_fields = ["project"]
    readonly_fields = ["created_at", "updated_at"]
    list_filter = ("name", "project", "priority")
    search_fields = ("name", "project__name")


class TaskAssetInline(admin.TabularInline):
    model = TaskAsset
    extra = 0


class ProjectAssetInline(GenericTabularInline):
    model = Asset
    extra = 0


class ProjectMerchItemInline(admin.StackedInline):
    model = ProjectMerchItem
    extra = 1


class ProjectStatusTrackingInline(admin.TabularInline):
    model = ProjectStatusTracking
    extra = 0
    readonly_fields = ["created_at", "created_by"]


class TaskRevisionInline(admin.TabularInline):
    """Limited inline for task revisions"""

    model = TaskRevision
    extra = 0
    max_num = 5  # Limit to 5 revisions shown inline
    fk_name = "parent_version"
    readonly_fields = ["status", "created_at"]
    fields = ["name", "assignee", "status", "created_at"]
    show_change_link = True

    def get_queryset(self, request):
        """Optimize queryset"""
        qs = super().get_queryset(request)
        return qs.select_related("assignee").order_by("-created_at")


@admin.register(TaskStatusTracking)
class TasksStatusTrackingAdmin(admin.ModelAdmin):
    list_display = ("task", "created_at", "created_by")
    autocomplete_fields = ["task", "created_by"]


@admin.register(Project)
class ProjectAdmin(admin.ModelAdmin):
    list_display = (
        "name",
        "client",
        "status",
        "start_date",
        "est_end_date",
        "task_count",
        "view_tasks_link",
    )
    search_fields = ("name", "description", "code")
    list_filter = ("status", "client", "complexity", "priority")
    autocomplete_fields = ["client", "parent"]
    readonly_fields = [
        "code",
        "created_at",
        "updated_at",
        "task_count",
        "view_tasks_link",
    ]

    # Don't show TaskInline by default - too many tasks can cause timeout
    # Users can manage tasks through the Task admin or add a few manually
    inlines = [
        ProjectAssetInline,
        ProjectMerchItemInline,
        ProjectStatusTrackingInline,
    ]

    fieldsets = (
        (
            "Basic Information",
            {
                "fields": (
                    "name",
                    "code",
                    "client",
                    "parent",
                    "description",
                    "billing_type",
                    "billing_amount",
                    "revenue_type",
                    "billing_cycle_day",
                )
            },
        ),
        ("Dates", {"fields": ("start_date", "est_end_date", "desired_due_date")}),
        (
            "Project Details",
            {
                "fields": (
                    "status",
                    "priority",
                    "complexity",
                    "brief",
                    "num_allowed_task_revisions",
                )
            },
        ),
        (
            "Merchandise (if applicable)",
            {
                "fields": (
                    "delivery_method",
                    "ship_to_name",
                    "ship_to_address",
                ),
                "classes": ("collapse",),
            },
        ),
        (
            "Metadata",
            {
                "fields": ("task_count", "view_tasks_link", "created_at", "updated_at"),
                "classes": ("collapse",),
            },
        ),
    )

    def get_queryset(self, request):
        """Optimize queryset with select_related"""
        qs = super().get_queryset(request)
        return qs.select_related("client", "parent")

    def task_count(self, obj):
        """Display task count"""
        if obj.pk:
            return obj.tasks.count()
        return 0

    task_count.short_description = "Tasks"

    def view_tasks_link(self, obj):
        """Link to view all tasks for this project"""
        if obj.pk:
            url = (
                reverse("admin:project_task_changelist")
                + f"?project__id__exact={obj.pk}"
            )
            count = obj.tasks.count()
            return format_html(
                '<a href="{}" class="button">View {} Tasks</a>', url, count
            )
        return "-"

    view_tasks_link.short_description = "Tasks"


@admin.register(Task)
class TaskAdmin(admin.ModelAdmin):
    list_display = (
        "name",
        "project",
        "assignee",
        "status",
        "priority",
        "due_at",
        "is_subtask",
    )
    search_fields = ("name", "description", "project__name", "id")
    list_filter = ("status", "priority", "is_ai_generated", "ai_suggestion_status")
    autocomplete_fields = [
        "project",
        "assignee",
        "assigned_by",
        "parent",
        "depends_on",
        "parent_version",
    ]
    readonly_fields = ["created_at", "updated_at", "created_by", "subtask_count"]
    list_per_page = 50  # Paginate to 50 tasks per page

    # Limit inlines to prevent timeout
    inlines = [TaskAssetInline, TaskTaggedObjectInline]

    fieldsets = (
        (
            "Basic Information",
            {"fields": ("name", "description", "section", "project", "parent")},
        ),
        ("Assignment", {"fields": ("assignee", "assigned_by", "priority", "status")}),
        (
            "Dependencies",
            {"fields": ("depends_on", "dependent_status"), "classes": ("collapse",)},
        ),
        ("Dates", {"fields": ("due_at",)}),
        (
            "AI Suggestions",
            {
                "fields": (
                    "is_ai_generated",
                    "ai_suggestion_status",
                    "ai_suggested_name",
                    "ai_suggested_description",
                    "ai_suggested_priority",
                    "ai_suggestion_reason",
                ),
                "classes": ("collapse",),
            },
        ),
        (
            "Revision Management",
            {"fields": ("parent_version", "subtask_count"), "classes": ("collapse",)},
        ),
        (
            "Metadata",
            {
                "fields": ("created_at", "updated_at", "created_by"),
                "classes": ("collapse",),
            },
        ),
    )

    def get_queryset(self, request):
        """Optimize queryset with select_related and prefetch_related"""
        qs = super().get_queryset(request)
        return qs.select_related(
            "project",
            "assignee",
            "assigned_by",
            "parent",
            "depends_on",
            "parent_version",
        ).prefetch_related("subtasks")

    def is_subtask(self, obj):
        """Check if task is a subtask"""
        return obj.parent is not None

    is_subtask.boolean = True
    is_subtask.short_description = "Is Subtask"

    def subtask_count(self, obj):
        """Display subtask count"""
        if obj.pk:
            return obj.subtasks.count()
        return 0

    subtask_count.short_description = "Subtasks"


@admin.register(SubTask)
class SubTaskAdmin(admin.ModelAdmin):
    pass


@admin.register(TimeTracker)
class TimeTrackerAdmin(admin.ModelAdmin):
    list_display = ("date", "user", "total_minutes")
    list_filter = ("date", "user")


@admin.register(MerchandiseOrder)
class MerchandiseOrderAdmin(admin.ModelAdmin):
    fields = (
        "client",
        "name",
        "description",
        "start_date",
        "est_end_date",
        "work_type",
        "merch_category",
        "merch_type",
        "merch_brand",
        "complexity",
        "status",
        "sizes",
        "decoration_method",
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
            kwargs["queryset"] = DeliveryMethod.objects.order_by("name")
        return super().formfield_for_foreignkey(db_field, request, **kwargs)
