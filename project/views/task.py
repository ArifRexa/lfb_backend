import calendar
import datetime
from datetime import timedelta

from django.contrib.postgres.aggregates import ArrayAgg
from django.contrib.postgres.expressions import ArraySubquery
from django.db import IntegrityError, transaction
from django.db.models import (
    Case,
    CharField,
    Count,
    DurationField,
    Exists,
    ExpressionWrapper,
    F,
    FloatField,
    IntegerField,
    Max,
    Min,
    OuterRef,
    PositiveIntegerField,
    Prefetch,
    Q,
    Subquery,
    Sum,
    Value,
    When,
)
from django.db.models.deletion import ProtectedError, RestrictedError
from django.db.models.functions import (
    Cast,
    Coalesce,
    Extract,
    JSONObject,
    Now,
    Round,
    TruncDate,
)
from django.http import StreamingHttpResponse
from django.utils import timezone
from django.utils.dateparse import parse_date, parse_duration
from django_filters.rest_framework import DjangoFilterBackend
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, OpenApiResponse, extend_schema
from rest_framework import decorators, request, response, status
from rest_framework.exceptions import ValidationError
from rest_framework.filters import OrderingFilter
from rest_framework.response import Response

from app.utils import format_duration_hhmmday, format_duration_hhmmss
from app.utils.filters import (
    AudienceFilter,
    ExtendedSearchFilter,
    ProximityOrderingFilter,
)
from app.utils.pagination import DummyPagination, StandardCursorPagination
from app.utils.views import BaseModelViewSet, ExportMixin
from client.models import Order as COrder
from client.models import Shipment
from library.utils import safe_filename, stream_files_as_zip
from project.constants import TaskAssetEntryTypeChoices, TaskStatusChoices
from project.filters import (
    BillableTaskReportFilterSet,
    TaskAssetFilterSet,
    TaskFilterSet,
    TaskSearchFilter,
    TimeTrackerFilterSet,
)
from project.models import (
    Project,
    SubTask,
    Task,
    TaskAsset,
    TaskComment,
    TaskRevision,
)
from project.models.task import (
    TaskArchive,
    TaskRecurrence,
    TaskStatusTracking,
    TimeTracker,
)
from project.pdf_branding import (
    LFB_COMPANY_ADDRESS,
    LFB_COMPANY_EMAIL,
    LFB_COMPANY_NAME,
    LFB_COMPANY_PHONE,
    LFB_COMPANY_WEBSITE,
    format_lfb_date_range,
    format_lfb_readable_datetime,
    lfb_logo_data_uri,
)
from project.serializers import (
    AcceptAISuggestionSerializer,
    ClientWiseTaskSerializer,
    ProjectWiseTaskSerializer,
    RunningTaskSerializer,
    TaskAssetSerializer,
    TaskAssignmentSerializer,
    TaskCommentSerializer,
    TaskRevisionDescriptionSerializer,
    TaskRevisionSerializer,
    TaskSerializer,
    TaskUpdateStatusSerializer,
)
from project.serializers.task import (
    ActiveTaskTimeTrackerSerializer,
    ArchivedTaskListSerializer,
    ProductionTimelineSerializer,
    TaskListSerializer,
    TaskOrderRowSerializer,
    TaskProjectUsersSerializer,
    TaskRecurrenceInstanceSerializer,
    TaskRecurrencePreviewSerializer,
    TaskRecurrenceSerializer,
    TaskStatusTrackingSerializer,
    TimeTrackerSerializer,
    UserWiseTimerElapsedTotalBreakdownSerializer,
)
from project.services import task_recurrence as recurrence_service
from project.utils.realtime import RealtimeService
from purchase_order.models import Order as POrder
from user.constants import UserRoleChoices
from user.models import User


def filter_leads_task(user):
    return (
        Q(assignee=user)
        | Q(assigned_by=user)
        | Q(assignee__superior=user)
        | Q(parent__assignee=user)
    )


def filter_jr_tasks(user):
    return Q(assignee=user) | Q(subtasks__assignee=user) | Q(revisions__assignee=user)


role_audience_lookups = {
    UserRoleChoices.OWNER: lambda user: Q(),
    UserRoleChoices.PROJECT_MANAGER: lambda user: (
        Q(assignee=user)
        | Q(assigned_by=user)
        | Q(assignee__isnull=True)
        | Q(assigned_by__isnull=True)
    ),
    UserRoleChoices.DESIGN_LEAD: filter_leads_task,
    UserRoleChoices.PRODUCTION_LEAD: filter_leads_task,
    UserRoleChoices.PHOTOGRAPHER_LEAD: filter_leads_task,
    UserRoleChoices.JR_DESIGNER: filter_jr_tasks,
    UserRoleChoices.JR_PRODUCTION: filter_jr_tasks,
    UserRoleChoices.JR_PHOTOGRAPHER: filter_jr_tasks,
    UserRoleChoices.WAREHOUSE: filter_jr_tasks,
    UserRoleChoices.OTHER: filter_jr_tasks,
}


BILLABLE_TASK_EXPORT_COLUMNS = [
    "id",
    "name",
    "is_timer_billable",
    "cumulative_hours",
    "min_timer_date",
    "max_timer_date",
    "created_at",
    "updated_at",
    "status",
    "invoice_id",
    "project_name",
    "assignee_name",
    "assigned_by_name",
    "project_id",
    "client_name",
    "due_at",
]

BILLABLE_TASK_EXPORT_RENAME_COLUMNS = {
    "id": "Task ID",
    "name": "Task Name",
    "is_timer_billable": "Billable",
    "cumulative_hours": "Tracked Hours",
    "min_timer_date": "First Tracked Date",
    "max_timer_date": "Last Tracked Date",
    "created_at": "Created At",
    "updated_at": "Updated At",
    "status": "Status",
    "timer_elapsed": "Total Elapsed Time",
    "invoice_id": "Invoice Code",
    "project_name": "Project Name",
    "assignee_name": "Assignee",
    "assigned_by_name": "Assigned By",
    "project_id": "Project ID",
    "client_name": "Client Name",
    "due_at": "Due At",
}

BILLABLE_TASK_PDF_HEADERS = [
    "Tracking Period",
    "Task Name",
    "Project Name",
    "Client Name",
    "Tracked Hours",
]


class TaskReportMixin(ExportMixin):
    report_querysets = {"get_billable_tasks": Task.objects.filter(is_billable=True)}
    billable_task_report_ordering = ["-created_at", "id"]
    billable_task_report_ordering_fields = BILLABLE_TASK_EXPORT_COLUMNS

    @staticmethod
    def _billable_task_time_tracker_filter(outer_ref="id", after=None, before=None):
        qs = TimeTracker.objects.filter(
            Q(task_id=OuterRef(outer_ref))
            | Q(task__parent_id=OuterRef(outer_ref))
            | Q(task__parent_version_id=OuterRef(outer_ref)),
        )
        if after:
            qs = qs.filter(date__gte=after)
        if before:
            qs = qs.filter(date__lte=before)
        return qs

    @staticmethod
    def _billable_task_related_task_ids_subquery():
        return Task.objects.filter(
            Q(id=OuterRef(OuterRef("id")))
            | Q(parent_id=OuterRef(OuterRef("id")))
            | Q(parent_version_id=OuterRef(OuterRef("id"))),
        ).values("id")

    @staticmethod
    def _billable_project_tasks_filter():
        return Task.objects.filter(
            project_id=OuterRef("pk"),
            parent__isnull=True,
            parent_version__isnull=True,
        )

    @classmethod
    def _billable_project_min_timer_date_subquery(cls):
        time_trackers = cls._billable_task_time_tracker_filter("id")
        return (
            cls._billable_project_tasks_filter()
            .annotate(
                task_min=Subquery(time_trackers.order_by("date").values("date")[:1])
            )
            .filter(task_min__isnull=False)
            .order_by("task_min")
            .values("task_min")[:1]
        )

    @classmethod
    def _billable_project_max_timer_date_subquery(cls):
        time_trackers = cls._billable_task_time_tracker_filter("id")
        return (
            cls._billable_project_tasks_filter()
            .annotate(
                task_max=Subquery(time_trackers.order_by("-date").values("date")[:1])
            )
            .filter(task_max__isnull=False)
            .order_by("-task_max")
            .values("task_max")[:1]
        )

    @staticmethod
    def _billable_task_tracking_period_bounds(request):
        params = request.query_params
        after = parse_date(params.get("tracking_period_after", "")) or parse_date(
            params.get("timer_date_range_after", "")
        )
        before = parse_date(params.get("tracking_period_before", "")) or parse_date(
            params.get("timer_date_range_before", "")
        )
        return after, before

    @staticmethod
    def _billable_task_cumulative_duration_subquery(after=None, before=None):
        qs = TimeTracker.objects.filter(
            task_id__in=Subquery(
                TaskReportMixin._billable_task_related_task_ids_subquery()
            )
        )
        if after:
            qs = qs.filter(date__gte=after)
        if before:
            qs = qs.filter(date__lte=before)
        return (
            qs.order_by()
            .values(_group=Value(1, output_field=IntegerField()))
            .annotate(
                total=Sum("total_duration", default=datetime.timedelta(0)),
            )
            .values("total")[:1]
        )

    def _apply_billable_task_report_filters(self, request, qs):
        backend = DjangoFilterBackend()
        filter_view = type(
            "BillableTaskReportFilterView",
            (),
            {"filterset_class": BillableTaskReportFilterSet},
        )()
        return backend.filter_queryset(request, qs, filter_view)

    def _order_billable_tasks_report_queryset(self, request, qs):
        ordering_view = type(
            "BillableTaskReportOrderingView",
            (),
            {
                "ordering": self.billable_task_report_ordering,
                "ordering_fields": self.billable_task_report_ordering_fields,
            },
        )()
        return OrderingFilter().filter_queryset(request, qs, ordering_view)

    @staticmethod
    def _format_billable_task_export_value(col, value):
        if col == "is_timer_billable" and value is not None:
            return "Yes" if value else "No"
        return value

    @staticmethod
    def _format_billable_task_tracking_period(min_date, max_date):
        return format_lfb_date_range(min_date, max_date) or "—"

    @classmethod
    def prepare_billable_task_pdf_rows(cls, queryset):
        rows = []
        for row in queryset.values(
            "min_timer_date",
            "max_timer_date",
            "name",
            "project_name",
            "client_name",
            "cumulative_hours",
        ):
            hours = row["cumulative_hours"]
            rows.append(
                [
                    cls._format_billable_task_tracking_period(
                        row["min_timer_date"],
                        row["max_timer_date"],
                    ),
                    row["name"] or "",
                    row["project_name"] or "",
                    row["client_name"] or "",
                    "" if hours is None else hours,
                ]
            )
        return BILLABLE_TASK_PDF_HEADERS, rows

    def _billable_tasks_export_kwargs(self, request):
        return {
            "request": request,
            "queryset": self.get_billable_tasks_report_queryset(request),
            "columns": BILLABLE_TASK_EXPORT_COLUMNS,
            "rename_columns": BILLABLE_TASK_EXPORT_RENAME_COLUMNS,
            "ordered_column": BILLABLE_TASK_EXPORT_COLUMNS,
            "format_types": [self._format_billable_task_export_value],
            "filename": f"Billable Tasks Report {timezone.now()}",
        }

    def get_billable_tasks_report_queryset(self, request):
        after, before = self._billable_task_tracking_period_bounds(request)
        time_trackers = self._billable_task_time_tracker_filter(
            after=after, before=before
        )
        cumulative_duration_subq = self._billable_task_cumulative_duration_subquery(
            after=after, before=before
        )
        qs = (
            Task.objects.filter(
                parent__isnull=True,
                parent_version__isnull=True,
            )
            .annotate(
                cumulative_hours=(
                    Round(
                        Coalesce(
                            ExpressionWrapper(
                                Extract(
                                    Subquery(cumulative_duration_subq),
                                    "epoch",
                                )
                                / Value(3600.0),
                                output_field=FloatField(),
                            ),
                            0.0,
                        ),
                        2,
                    )
                ),
                min_timer_date=Subquery(
                    time_trackers.order_by("date").values("date")[:1]
                ),
                max_timer_date=Subquery(
                    time_trackers.order_by("-date").values("date")[:1]
                ),
                project_name=F("project__name"),
                assignee_name=F("assignee__name"),
                assigned_by_name=F("assigned_by__name"),
                invoice_id=F("invoice_task_line__invoice_id"),
                client_name=F("project__client__name"),
            )
            .values(
                "id",
                "name",
                "is_timer_billable",
                "cumulative_hours",
                "min_timer_date",
                "max_timer_date",
                "created_at",
                "updated_at",
                "status",
                "invoice_id",
                "project_name",
                "assignee_name",
                "assigned_by_name",
                "project_id",
                "client_name",
                "due_at",
            )
        )
        qs = self._apply_billable_task_report_filters(request, qs)
        search = request.query_params.get("search", "").strip()

        if search:
            qs = qs.filter(Q(name__icontains=search) | Q(id__icontains=search))

        return self._order_billable_tasks_report_queryset(request, qs)

    @decorators.action(
        methods=["get"],
        detail=False,
        url_path="reports/billable-tasks",
        filterset_class=BillableTaskReportFilterSet,
    )
    def get_billable_tasks(self, request):
        qs = self.paginate_queryset(self.get_billable_tasks_report_queryset(request))
        return self.get_paginated_response(qs)

    @decorators.action(
        methods=["get"],
        detail=False,
        url_path="reports/billable-tasks/export/xlsx",
    )
    def export_billable_tasks_xlsx(self, request):
        return ExportMixin.export_xlsx(
            self, **self._billable_tasks_export_kwargs(request)
        )

    @decorators.action(
        methods=["get"],
        detail=False,
        url_path="reports/billable-tasks/export/pdf",
    )
    def export_billable_tasks_pdf(self, request):
        queryset = self.get_billable_tasks_report_queryset(request)
        headers, rows = self.prepare_billable_task_pdf_rows(queryset)
        return self.export_pdf(
            request=request,
            template_name="project/billable_task.html",
            title="Tasks Report",
            filename=f"Tasks Report {timezone.now()}",
            prepared_export=(headers, rows),
            extra_context={
                "report_title": "TASKS REPORT",
                "column_widths": ["16%", "20%", "18%", "30%", "16%"],
                "generated_at": format_lfb_readable_datetime(),
                "logo_data_uri": lfb_logo_data_uri(),
                "company_name": LFB_COMPANY_NAME,
                "company_address": LFB_COMPANY_ADDRESS,
                "company_email": LFB_COMPANY_EMAIL,
                "company_phone": LFB_COMPANY_PHONE,
                "company_website": LFB_COMPANY_WEBSITE,
            },
        )


class TaskViewSet(BaseModelViewSet, TaskReportMixin):
    queryset = (
        Task.objects.select_related(
            "parent",
            "depends_on",
            "assignee",
            "assigned_by",
            "parent_version",
            "purchase_order",
            "customer_order",
            "billing",
        )
        .prefetch_related(
            "revisions",
            "tagged_objects",
            "shipments",
        )
        .all()
        .alias(
            total_elapsed_time=(
                Sum(
                    "timer_elapsed",
                    filter=Q(is_timer_running=False),
                    default=timedelta(0),
                )
            ),
            total_subtask_elapsed_time=(
                Sum(
                    "subtasks__timer_elapsed",
                    filter=Q(subtasks__is_timer_running=False)
                    & ~Q(subtasks__status=TaskStatusChoices.ARCHIVED),
                    default=timedelta(0),
                )
            ),
            total_revision_elapsed_time=(
                Sum(
                    "revisions__timer_elapsed",
                    filter=Q(revisions__is_timer_running=False),
                    default=timedelta(0),
                )
            ),
        )
        .annotate(
            count_subtasks=Count(
                "subtasks", filter=~Q(subtasks__status=TaskStatusChoices.ARCHIVED)
            ),
            count_completed_subtasks=Count(
                "subtasks",
                filter=Q(subtasks__status=TaskStatusChoices.COMPLETED)
                & ~Q(subtasks__status=TaskStatusChoices.ARCHIVED),
            ),
            count_revisions=Count("revisions"),
            count_files=Count("taskasset", distinct=True),
            timer_elapsed_total=(
                F("total_elapsed_time")
                + F("total_subtask_elapsed_time")
                + F("total_revision_elapsed_time")
            ),
            customer_order_date=F("customer_order__order_date"),
            desired_delivery_date=F("customer_order__desired_delivery_date"),
            in_hands_date=TruncDate("customer_order__delivered_at"),
            has_recurrence_template=Exists(
                TaskRecurrence.objects.filter(template_task_id=OuterRef("pk"))
            ),
        )
    )

    action_querysets = {
        "list": Task.objects.select_related(
            "parent",
            "assignee",
            "assigned_by",
            "project",
            "parent__project",
            "customer_order",
            "purchase_order",
            "billing",
        )
    }
    serializer_class = TaskSerializer
    filterset_class = TaskFilterSet
    filter_backends = [
        AudienceFilter,
        DjangoFilterBackend,
        TaskSearchFilter,
        ProximityOrderingFilter,
    ]
    action_serializers = {
        "list": TaskListSerializer,
        "assign_user": TaskAssignmentSerializer,
        "update_status": TaskUpdateStatusSerializer,
        "list_or_add_asset": TaskAssetSerializer,
        "list_or_add_comment": TaskCommentSerializer,
        "list_or_add_revision": TaskRevisionSerializer,
        "get_or_set_status": TaskUpdateStatusSerializer,
        "running_task_list": RunningTaskSerializer,
        "start_time_tracker": None,
        "stop_time_tracker": None,
        "update-user-tracker-timer": None,
        "get_status_tracking": TaskStatusTrackingSerializer,
        "list_mini": TaskProjectUsersSerializer,
        "user_wise_timer_elapsed_total_breakdown": UserWiseTimerElapsedTotalBreakdownSerializer,
        "active_timetracker_users": ActiveTaskTimeTrackerSerializer,
        "production_timeline": ProductionTimelineSerializer,
        "recurrence": TaskRecurrenceSerializer,
        "recurrence_pause": TaskRecurrenceSerializer,
        "recurrence_resume": TaskRecurrenceSerializer,
        "recurrence_stop": TaskRecurrenceSerializer,
        "recurrence_instances": TaskRecurrenceInstanceSerializer,
        "recurrence_preview": TaskRecurrencePreviewSerializer,
    }
    ordering = ["order", "id"]
    ordering_fields = [
        "name",
        "created_at",
        "due_at",
        "priority",
        "order",
    ]
    # audience_lookups = role_audience_lookups

    def get_queryset(self):
        user = self.request.user
        role = getattr(user, "role", None)
        qs = super().get_queryset()
        if role:
            role_based_action_required_annotations = {
                UserRoleChoices.CLIENT: Count(
                    "id",
                    filter=Q(
                        parent__isnull=True,
                        status=TaskStatusChoices.REVIEW,
                        project__client=user,
                    ),
                ),
                UserRoleChoices.DESIGN_LEAD: Count(
                    "subtasks",
                    filter=Q(assigned_by=user, status=TaskStatusChoices.SUBMITTED),
                ),
                UserRoleChoices.PRODUCTION_LEAD: Count(
                    "subtasks",
                    filter=Q(assigned_by=user, status=TaskStatusChoices.SUBMITTED),
                ),
            }
            qs = qs.annotate(
                count_action_required=role_based_action_required_annotations.get(
                    role, Value(0)
                )
            )

        return qs

    def destroy(self, request, *args, **kwargs):
        task = self.get_object()

        if sub_tasks := list(
            task.subtasks.exclude(status=TaskStatusChoices.ARCHIVED).values(
                "id", "name", "status"
            )
        ):
            return response.Response(
                {
                    "detail": "Task cannot be deleted because it has subtasks.",
                    "subtasks": sub_tasks,
                },
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            if task.customer_order_id or task.purchase_order_id or task.shipment_id:
                raise ValidationError(
                    "Task cannot be deleted because it is used in other records, i.e. Customer Order, Purchase Order, Shipment."
                )
            task.is_active = False
            task.save(update_fields=["is_active"])
            # Publish real time event to Channels
            RealtimeService.publish("task_deleted", {"task_id": task.id})
            return response.Response(
                status=status.HTTP_204_NO_CONTENT,
                data={"detail": "Task deleted successfully"},
            )

        except (ProtectedError, RestrictedError, IntegrityError):
            return response.Response(
                {
                    "detail": "Task cannot be deleted because it is used in other records."
                },
                status=status.HTTP_409_CONFLICT,
            )

    @decorators.action(detail=False, methods=["patch"], url_path="reorder")
    @transaction.atomic
    def reorder(self, request):
        serializer = TaskOrderRowSerializer(data=request.data, many=True)

        serializer.is_valid(raise_exception=True)

        payload = serializer.validated_data

        task_map = {
            task.id: task
            for task in Task.objects.filter(id__in=[x["id"] for x in payload])
        }

        updated_tasks = []

        for item in payload:
            task = task_map[item["id"]]
            task.order = item["order"]

            updated_tasks.append(task)

        Task.objects.bulk_update(updated_tasks, ["order"])

        updated_queryset = Task.objects.filter(
            id__in=[task.id for task in updated_tasks]
        ).order_by("order")

        response_serializer = TaskSerializer(updated_queryset, many=True)

        return Response(response_serializer.data, status=status.HTTP_200_OK)

    @decorators.action(methods=["get"], detail=False, url_path="running-task-list")
    def running_task_list(self, request):
        qs = Task.objects.filter(
            # is_timer_running=True,
            user_time_trackers__user=request.user,
            user_time_trackers__is_active=True,
        ).distinct()
        serializer = self.get_serializer(qs, many=True)
        return response.Response(serializer.data)

    @extend_schema(tags=["Task Timer"])
    @decorators.action(
        methods=["get"],
        detail=False,
        url_path="active-timetracker-users",
    )
    def active_timetracker_users(self, request, *args, **kwargs):

        def _related_tracker_duration_subquery(*, extra_filter=Q()):
            return (
                TimeTracker.objects.filter(
                    extra_filter,
                    Q(task_id=OuterRef("task_id"))
                    | Q(task__parent_id=OuterRef("task_id"))
                    | Q(task__parent_version_id=OuterRef("task_id")),
                )
                .order_by()
                .values(_group=Value(1, output_field=IntegerField()))
                .annotate(total=Sum("total_duration", default=timedelta(0)))
                .values("total")[:1]
            )

        zero = Value(timedelta(0), output_field=DurationField())
        active_duration = Case(
            When(
                is_active=True,
                started_at__isnull=False,
                then=ExpressionWrapper(
                    Now() - F("started_at"),
                    output_field=DurationField(),
                ),
            ),
            default=zero,
            output_field=DurationField(),
        )
        user_task_only = Coalesce(
            Subquery(
                TimeTracker.objects.filter(
                    user_id=OuterRef("user_id"),
                    task_id=OuterRef("task_id"),
                )
                .order_by()
                .values("user_id", "task_id")
                .annotate(total=Sum("total_duration", default=timedelta(0)))
                .values("total")[:1],
                output_field=DurationField(),
            ),
            zero,
        )
        all_total = Coalesce(
            Subquery(
                _related_tracker_duration_subquery(), output_field=DurationField()
            ),
            zero,
        )
        user_total = Coalesce(
            Subquery(
                _related_tracker_duration_subquery(
                    extra_filter=Q(user_id=OuterRef("user_id"))
                ),
                output_field=DurationField(),
            ),
            zero,
        )

        tasks_subquery = (
            TimeTracker.objects.filter(user_id=OuterRef("id"), is_active=True)
            .order_by("task_id")
            .values(
                data=JSONObject(
                    task_id=F("task_id"),
                    task_name=F("task__name"),
                    # task_total_duration=F("task__timer_elapsed"),
                    # tracker_total_duration=F("total_duration"),
                    timer_status=JSONObject(
                        is_running=F("is_active"),
                        started_at=F("started_at"),
                        current_duration=ExpressionWrapper(
                            user_task_only + active_duration,
                            output_field=DurationField(),
                        ),
                        total_duration=ExpressionWrapper(
                            all_total + active_duration,
                            output_field=DurationField(),
                        ),
                        user_total_duration=ExpressionWrapper(
                            user_total + active_duration,
                            output_field=DurationField(),
                        ),
                    ),
                )
            )
        )

        qs = (
            User.objects.filter(
                Exists(
                    TimeTracker.objects.filter(user_id=OuterRef("pk"), is_active=True)
                )
            )
            .annotate(tasks=ArraySubquery(tasks_subquery))
            .values("id", "name", "tasks")
            .order_by("name", "id")
        )

        page = self.paginate_queryset(qs)
        if page is not None:
            return self.get_paginated_response(page)
        return response.Response(list(qs))

    @decorators.action(detail=False, methods=["get"], url_path="export/xlsx")
    def export_xlsx(self, request):
        cumulative_duration_subq = self._billable_task_cumulative_duration_subquery()

        def format_elapsed_time(col, value):
            if col != "timer_elapsed_total" or value in (None, ""):
                return value
            return format_duration_hhmmss(value)

        return super().export_xlsx(
            request,
            queryset=self.filter_queryset(self.get_queryset()).annotate(
                timer_elapsed_total=Coalesce(
                    Subquery(cumulative_duration_subq, output_field=DurationField()),
                    Value(timedelta(0), output_field=DurationField()),
                    output_field=DurationField(),
                )
            ),
            columns=[
                "id",
                "name",
                "status",
                "priority",
                "due_at",
                "project__name",
                "assignee__name",
                "assigned_by__name",
                "parent__name",
                "purchase_order__code",
                "customer_order__code",
                "timer_elapsed_total",
                "created_at",
                "updated_at",
            ],
            rename_columns={
                "id": "ID",
                "name": "Task Name",
                "status": "Status",
                "priority": "Priority",
                "due_at": "Due Date",
                "project__name": "Project",
                "assignee__name": "Assignee",
                "assigned_by__name": "Assigned By",
                "purchase_order__code": "Purchase Order",
                "customer_order__code": "Customer Order",
                "timer_elapsed_total": "Total Elapsed Time",
                "parent__name": "Parent Task",
                "created_at": "Created At",
                "updated_at": "Updated At",
            },
            ordered_column=[
                "id",
                "name",
                "project__name",
                "status",
                "priority",
                "due_at",
            ],
            format_types=[format_elapsed_time],
            filename=f"Tasks {timezone.now()}",
        )

    @extend_schema(
        parameters=[
            OpenApiParameter(
                name="project",
                description="Project ID",
                required=False,
                type=OpenApiTypes.NUMBER,
                location=OpenApiParameter.QUERY,
            )
        ]
    )
    @decorators.action(
        methods=["get"],
        detail=False,
        url_path="summary",
        pagination_class=DummyPagination,
    )
    def get_task_summary(self, request, *args, **kwargs):
        status_aggregations = {
            status: Count(
                "id",
                filter=Q(status=status),
            )
            for status in TaskStatusChoices.values
        }
        project_id = request.query_params.get("project")
        user = request.user
        role = user.role
        role_audience_filtering = role_audience_lookups.get(role)
        filters = Q(parent__isnull=True)
        if role_audience_filtering:
            filters = filters & role_audience_filtering(user)
        if project_id:
            filters = filters & Q(project_id=project_id)
        qs = self.filter_queryset(Task.objects.filter(filters))
        data = qs.aggregate(**status_aggregations)
        return self.get_paginated_response(
            self.paginate_queryset(
                [{"status": status, "count": count} for status, count in data.items()]
            )
        )

    @decorators.action(methods=["post"], detail=True, url_path="assign-user")
    def assign_user(self, request, pk=None, *args, **kwargs):
        serializer = self.get_serializer(
            data=request.data, instance=self.get_object(), partial=True
        )
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return response.Response(serializer.data)

    @decorators.action(methods=["get"], detail=True, url_path="subtasks")
    def get_subtasks(self, request, pk=None, *args, **kwargs):
        qs = SubTask.objects.exclude(status=TaskStatusChoices.ARCHIVED).filter(
            parent_id=pk
        )
        page = self.paginate_queryset(qs)
        serializer = self.get_serializer(page, many=True)
        return self.get_paginated_response(serializer.data)

    @extend_schema(
        parameters=[
            OpenApiParameter(
                "entry_type",
                description="Type of entry to filter by",
                required=False,
                enum=TaskAssetEntryTypeChoices,
            )
        ]
    )
    @decorators.action(
        methods=["get", "post"],
        detail=True,
        url_path="files",
    )
    def list_or_add_asset(self, request, pk=None, *args, **kwargs):
        if request.method == "POST":
            serializer = self.get_serializer(data=request.data)
            serializer.is_valid(raise_exception=True)
            serializer.save()
            return response.Response(serializer.data)
        filterset = TaskAssetFilterSet(
            data=request.query_params,
            queryset=TaskAsset.objects.filter(task=pk),
            request=request,
        )
        qs = filterset.qs
        page = self.paginate_queryset(qs)
        serializer = self.get_serializer(page, many=True)
        return self.get_paginated_response(serializer.data)

    @extend_schema(
        parameters=[
            OpenApiParameter(
                "entry_type",
                description="Type of entry to filter by",
                required=False,
                enum=TaskAssetEntryTypeChoices,
            )
        ],
        responses={(200, "application/zip"): OpenApiTypes.BINARY},
    )
    @decorators.action(
        methods=["get"],
        detail=True,
        url_path="files/download",
    )
    def download_files(self, request, pk=None, *args, **kwargs):
        task = self.get_object()
        filterset = TaskAssetFilterSet(
            data=request.query_params,
            queryset=TaskAsset.objects.filter(task=pk).select_related("asset"),
            request=request,
        )
        assets = [ta.asset for ta in filterset.qs if ta.asset and ta.asset.file]
        if not assets:
            return response.Response(
                {"detail": "No files found for this task."},
                status=status.HTTP_404_NOT_FOUND,
            )

        zip_name = safe_filename(f"task-{task.id}-{task.name or 'files'}.zip")
        streaming_response = StreamingHttpResponse(
            stream_files_as_zip(asset.file for asset in assets),
            content_type="application/zip",
        )
        streaming_response["Content-Disposition"] = f'attachment; filename="{zip_name}"'
        return streaming_response

    @decorators.action(
        methods=["delete"],
        detail=True,
        url_path=r"delete-asset/(?P<task_asset_id>[^/.]+)",
    )
    def delete_asset(self, request, pk=None, task_asset_id=None, *args, **kwargs):

        try:
            task_asset = TaskAsset.objects.get(id=task_asset_id, task_id=pk)
            task_asset.delete()
            return response.Response(
                {"detail": "Asset deleted successfully."},
                status=status.HTTP_204_NO_CONTENT,
            )
        except TaskAsset.DoesNotExist:
            return response.Response(
                {"detail": "Asset not found."}, status=status.HTTP_404_NOT_FOUND
            )

    @decorators.action(methods=["patch"], detail=True, url_path="update-status")
    def update_status(self, request, pk=None, *args, **kwargs):
        serializer = self.get_serializer(
            data=request.data, instance=self.get_object(), partial=True
        )
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return response.Response(serializer.data)

    @extend_schema(
        request=AcceptAISuggestionSerializer,
        responses={
            200: OpenApiResponse(
                response=TaskSerializer,
                description="AI suggestion accepted successfully",
            ),
            400: OpenApiResponse(description="No pending AI suggestions to accept"),
            500: OpenApiResponse(description="Failed to accept AI suggestion"),
        },
        summary="Accept AI-suggested task changes",
        description=(
            "Accept AI-suggested changes and apply them to the task. "
            "Project Manager can optionally edit the AI suggestions before accepting. "
            "All fields in the request body are optional. If provided, they will replace "
            "the AI suggestions before applying to the task."
        ),
    )
    @decorators.action(methods=["post"], detail=True, url_path="accept-ai-suggestion")
    def accept_ai_suggestion(self, request, pk=None, *args, **kwargs):
        """
        Accept AI-suggested changes and apply them to the task.
        PM can optionally edit the AI suggestions before accepting.

        Request body (all optional):
        {
            "name": "Edited task name",
            "description": "Edited description",
            "priority": 2
        }
        """
        task = self.get_object()

        if task.ai_suggestion_status != Task.AISuggestionStatus.PENDING:
            return response.Response(
                {"success": False, "error": "No pending AI suggestions to accept"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Allow PM to edit the suggestions before accepting
        edited_name = request.data.get("name")
        edited_description = request.data.get("description")
        edited_priority = request.data.get("priority")

        # Apply PM's edits to the suggestion fields if provided
        if edited_name is not None:
            task.ai_suggested_name = edited_name
        if edited_description is not None:
            task.ai_suggested_description = edited_description
        if edited_priority is not None:
            task.ai_suggested_priority = edited_priority

        # Now accept the (possibly edited) suggestions
        success = task.accept_ai_suggestion()

        if success:
            serializer = self.get_serializer(task)
            return response.Response(
                {
                    "success": True,
                    "message": f'Task "{task.name}" updated and approved',
                    "task": serializer.data,
                }
            )
        else:
            return response.Response(
                {"success": False, "error": "Failed to accept AI suggestion"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

    @decorators.action(methods=["post"], detail=True, url_path="reject-ai-suggestion")
    def reject_ai_suggestion(self, request, pk=None, *args, **kwargs):
        """
        Reject AI-suggested changes and keep the original task data.
        PM endpoint to reject AI suggestions.
        """
        task = self.get_object()

        if task.ai_suggestion_status != Task.AISuggestionStatus.PENDING:
            return response.Response(
                {"success": False, "error": "No pending AI suggestions to reject"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        success = task.reject_ai_suggestion()

        if success:
            serializer = self.get_serializer(task)
            return response.Response(
                {
                    "success": True,
                    "message": f'AI suggestions rejected for task "{task.name}"',
                    "task": serializer.data,
                }
            )
        else:
            return response.Response(
                {"success": False, "error": "Failed to reject AI suggestion"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

    @decorators.action(methods=["post", "get"], detail=True, url_path="comments")
    def list_or_add_comment(self, request, pk, *args, **kwargs):
        if request.method == "POST":
            serializer = self.get_serializer(data=request.data)
            serializer.is_valid(raise_exception=True)
            serializer.save()
            return response.Response(serializer.data)
        else:
            qs = TaskComment.objects.filter(task=pk).order_by("-created_at")
            page = self.paginate_queryset(qs)
            serializer = self.get_serializer(page, many=True)
            return self.get_paginated_response(serializer.data)

    @extend_schema(
        parameters=[
            OpenApiParameter(
                name="comment_pk",
                description="Primary key of the comment",
                required=True,
                type=int,
                location=OpenApiParameter.PATH,
            )
        ],
        responses={
            200: OpenApiResponse(
                response=TaskCommentSerializer,
                description="Comment retrieved/updated successfully",
            ),
            204: OpenApiResponse(description="Comment deleted successfully"),
            403: OpenApiResponse(description="Permission denied"),
            404: OpenApiResponse(description="Comment not found"),
        },
    )
    @decorators.action(
        methods=["get", "put", "patch", "delete"],
        detail=True,
        url_path="comments/(?P<comment_pk>[^/.]+)",
    )
    def comment_detail(self, request, pk, comment_pk=None, *args, **kwargs):
        """
        Retrieve, update or delete a specific comment for a task
        """
        try:
            comment = TaskComment.objects.get(pk=comment_pk, task_id=pk)
        except TaskComment.DoesNotExist:
            return response.Response(
                {"detail": "Comment not found."}, status=status.HTTP_404_NOT_FOUND
            )

        # Check permissions - only allow modification by the comment creator
        if request.method in ["PUT", "PATCH", "DELETE"]:
            if comment.created_by != request.user:
                return response.Response(
                    {"detail": "You do not have permission to modify this comment."},
                    status=status.HTTP_403_FORBIDDEN,
                )

        if request.method == "GET":
            serializer = TaskCommentSerializer(
                comment, context=self.get_serializer_context()
            )
            return response.Response(serializer.data)
        elif request.method == "PUT":
            serializer = TaskCommentSerializer(
                comment,
                data=request.data,
                partial=False,
                context=self.get_serializer_context(),
            )
            serializer.is_valid(raise_exception=True)
            serializer.save()
            return response.Response(serializer.data)
        elif request.method == "PATCH":
            serializer = TaskCommentSerializer(
                comment,
                data=request.data,
                partial=True,
                context=self.get_serializer_context(),
            )
            serializer.is_valid(raise_exception=True)
            serializer.save()
            return response.Response(serializer.data)
        elif request.method == "DELETE":
            comment.delete()
            return response.Response(
                {"detail": "Comment deleted successfully."},
                status=status.HTTP_204_NO_CONTENT,
            )

    @decorators.action(methods=["get", "post"], detail=True, url_path="revisions")
    def list_or_add_revision(self, request, pk, *args, **kwargs):
        if request.method == "POST":
            data = request.data
            data["parent_version_id"] = pk
            serializer = self.get_serializer(data=data)
            serializer.is_valid(raise_exception=True)
            serializer.save()
            return response.Response(serializer.data)
        qs = TaskRevision.objects.filter(parent_version_id=pk).order_by("-created_at")
        page = self.paginate_queryset(qs)
        serializer = self.get_serializer(page, many=True)
        return self.get_paginated_response(serializer.data)

    @extend_schema(
        responses={
            200: OpenApiResponse(
                response=TaskRevisionDescriptionSerializer,
                description="AI-generated comprehensive revision description for the next revision",
            ),
            400: OpenApiResponse(description="Invalid task ID"),
            500: OpenApiResponse(description="Failed to generate description"),
        },
        summary="Generate AI revision description for next task revision",
        description=(
            "Analyzes task and all revisions with comments to generate description for the NEXT revision. "
            "If task has no revisions: uses task description + task comments. "
            "If task has revisions: uses task + ALL revision descriptions + LATEST revision comments."
        ),
    )
    @decorators.action(
        methods=["get"],
        detail=True,
        url_path="generate-revision-description",
    )
    def generate_revision_description(self, request, pk=None, *args, **kwargs):
        """
        Generate AI-powered comprehensive revision description based on comments.

        This endpoint:
        1. Takes a task_id
        2. If task has NO revisions: Uses task description + task comments
        3. If task HAS revisions: Uses task + ALL revision descriptions + LATEST revision comments
        4. Returns comprehensive description for the NEXT revision

        URL: GET /api/v1/tasks/{task_id}/generate-revision-description/

        No request body needed - all data is retrieved from the database.
        """
        from ai_agents.agents import generate_revision_description

        try:
            task_id_int = int(pk)
        except (ValueError, TypeError):
            return response.Response(
                {
                    "success": False,
                    "error": "Invalid task_id. Must be an integer.",
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Generate description using AI agent
        result = generate_revision_description(task_id=task_id_int)

        if not result.get("success"):
            return response.Response(
                result,
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

        # Return successful result
        return response.Response(result, status=status.HTTP_200_OK)

    @decorators.action(methods=["patch", "get", "post"], detail=True, url_path="status")
    def get_or_set_status(self, request, pk, *args, **kwargs):
        if self.request.method in ["post", "patch", "put"]:
            serializer = self.get_serializer(
                data=request.data, instance=self.get_object(), partial=True
            )
            serializer.is_valid(raise_exception=True)
            serializer.save()
            return response.Response(serializer.data)
        instance = Task.objects.filter(id=pk).values("id", "status").first()
        return response.Response(self.get_serializer(instance).data)

    def _get_timer_status(self, task_id: int, user: User):
        """Get the timer status for a task
        `current_duration` is the duration of the task only, not the duration of the subtasks or revisions
        `total_duration` is the total duration of the task and the subtasks and revisions
        `user_total_duration` is the total duration of the task and the subtasks and revisions for the user
        """

        task_total_duration = TimeTracker.objects.filter(
            Q(task_id=task_id)
            | Q(task__parent=task_id)
            | Q(task__parent_version=task_id)
        ).aggregate(
            user_total_duration=Sum(
                "total_duration", default=timedelta(0), filter=Q(user=user)
            ),
            all_total_duration=(Sum("total_duration", default=timedelta(0))),
            user_task_only_duration=(
                Sum(
                    "total_duration",
                    default=timedelta(0),
                    filter=Q(user=user, task=task_id),
                )
            ),
        )

        latest_timer = (
            TimeTracker.objects.filter(task_id=task_id, user=user)
            .order_by("-date", "-id")
            .first()
        )
        active_duration = timedelta(0)
        if latest_timer and latest_timer.is_active and latest_timer.started_at:
            active_duration = timezone.now() - latest_timer.started_at

        current_duration = (
            task_total_duration["user_task_only_duration"] + active_duration
        )
        total_duration = task_total_duration["all_total_duration"] + active_duration
        user_total_duration = (
            task_total_duration["user_total_duration"] + active_duration
        )

        data = {
            "is_running": latest_timer.is_active if latest_timer else False,
            "started_at": latest_timer.started_at if latest_timer else None,
            "current_duration": str(
                current_duration
            ),  # current duration is the duration of the task only, not the duration of the subtasks or revisions
            "total_duration": str(
                total_duration
            ),  # total duration of the task and the subtasks and revisions
            "user_total_duration": str(
                user_total_duration
            ),  # total duration of the task and the subtasks and revisions
        }

        return data

    @extend_schema(tags=["Task Timer"])
    @decorators.action(methods=["post"], detail=True, url_path="start-timer")
    def start_time_tracker(self, request, pk, *args, **kwargs):
        today = timezone.localdate()
        tracker, _ = TimeTracker.objects.get_or_create(
            date=today,
            user=request.user,
            task_id=pk,
            defaults={
                "started_at": timezone.now(),
            },
        )
        tracker.start()
        task = tracker.task
        if task.status == TaskStatusChoices.PENDING:
            task.status = TaskStatusChoices.IN_PROGRESS
            task.save()
        # Publish real time event to Channels
        RealtimeService.publish("task_timer_started", {"task_id": pk})

        return response.Response(
            {
                "message": "Timer Started",
                **self._get_timer_status(task_id=pk, user=request.user),
            }
        )

    @extend_schema(tags=["Task Timer"])
    @decorators.action(methods=["post"], detail=True, url_path="stop-timer")
    def stop_time_tracker(self, request, pk, *args, **kwargs):
        today = timezone.localdate()
        tracker = (
            TimeTracker.objects.filter(
                # date=today,
                user=request.user,
                task_id=pk,
                is_active=True,
            )
            .order_by("-date", "-id")
            .first()
        )

        if tracker:
            tracker.stop()
            # Publish real time event to Channels
            RealtimeService.publish("task_timer_stopped", {"task_id": pk})

        return response.Response(
            {
                "message": "Timer Stopped",
                **self._get_timer_status(task_id=pk, user=request.user),
            }
        )

    @extend_schema(
        tags=["Task Timer"],
    )
    @decorators.action(methods=["get"], detail=True, url_path="timer-status")
    def timer_status(self, request, pk, *args, **kwargs):
        return response.Response(self._get_timer_status(task_id=pk, user=request.user))

    @extend_schema(tags=["Task Timer"])
    @decorators.action(
        methods=["get"],
        detail=True,
        url_path="user-wise-timer-elapsed-total-breakdown",
    )
    def user_wise_timer_elapsed_total_breakdown(self, request, pk, *args, **kwargs):

        qs = (
            User.objects.annotate(
                total_duration=Sum(
                    "time_trackers__total_duration",
                    filter=Q(time_trackers__task_id=pk)
                    | Q(time_trackers__task__parent=pk)
                    | Q(time_trackers__task__parent_version=pk),
                    default=timedelta(0),
                ),
                timer_breakdown=ArrayAgg(
                    JSONObject(
                        id=F("time_trackers__id"),
                        date=F("time_trackers__date"),
                        total_duration=F("time_trackers__total_duration"),
                    ),
                    filter=Q(time_trackers__task_id=pk)
                    | Q(time_trackers__task__parent=pk)
                    | Q(time_trackers__task__parent_version=pk),
                ),
            )
            .filter(total_duration__gt=timedelta(0))
            .values("id", "name", "total_duration", "timer_breakdown")
            .order_by("-total_duration")
        )

        page = self.paginate_queryset(qs)
        serializer = self.get_serializer(page if page is not None else qs, many=True)
        if page is not None:
            return self.get_paginated_response(serializer.data)
        return response.Response(serializer.data)

    @decorators.action(methods=["get"], detail=True, url_path="status-tracking")
    def get_status_tracking(self, request, pk=None, *args, **kwargs):
        qs = (
            TaskStatusTracking.objects.filter(task_id=pk)
            .select_related("task", "created_by", "new_assignee", "old_assignee")
            .order_by("-created_at")
        )
        page = self.paginate_queryset(qs)
        serializer = self.get_serializer(page, many=True)
        return self.get_paginated_response(serializer.data)

    @extend_schema(tags=["Update User Tracker Timer"])
    @decorators.action(
        methods=["patch"], detail=True, url_path="update-user-tracker-timer"
    )
    def update_user_tracker_timer(self, request, pk, *args, **kwargs):
        task: Task = Task.objects.get(id=pk)
        today = timezone.now().date()

        # delete all the existing timetracker for that task and that user
        TimeTracker.objects.filter(task=task, user=request.user).delete()

        tracker_obj_for_user, _ = TimeTracker.objects.get_or_create(
            task=task,
            user=request.user,
            date=today,
        )
        tracker_obj_for_user.start()
        tracker_obj_for_user.stop()

        previous_user_time = request.data.get("previous_user_time")
        updated_user_time = request.data.get("updated_user_time")

        previous_user_duration = (
            parse_duration(previous_user_time)
            if isinstance(previous_user_time, str)
            else previous_user_time
        ) or timedelta()
        updated_user_duration = (
            parse_duration(updated_user_time)
            if isinstance(updated_user_time, str)
            else updated_user_time
        ) or tracker_obj_for_user.total_duration

        tracker_obj_for_user.total_duration = updated_user_duration
        tracker_obj_for_user.save()

        task.timer_elapsed = task.timer_elapsed - previous_user_duration
        task.timer_elapsed += updated_user_duration
        task.save()
        return response.Response(
            {
                "message": "User tracker timer updated successfully",
                "user_total_duration": str(updated_user_duration),
                "total_duration": str(task.timer_elapsed),
            }
        )

    @decorators.action(
        methods=["get"],
        detail=False,
        url_path="list-mini",
        pagination_class=StandardCursorPagination,
    )
    def list_mini(self, request, *args, **kwargs):
        qs = self.filter_queryset(
            Task.objects.all()
            .select_related("assignee", "project", "project__client", "assigned_by")
            .order_by("name")
        )
        page = self.paginate_queryset(qs)
        serializer = self.get_serializer(page, many=True)
        return self.get_paginated_response(serializer.data)

    @extend_schema(
        parameters=[
            OpenApiParameter(
                name="start_date",
                type=OpenApiTypes.DATE,
                location=OpenApiParameter.QUERY,
                required=False,
                description="Start of the date range (inclusive).",
            ),
            OpenApiParameter(
                name="end_date",
                type=OpenApiTypes.DATE,
                location=OpenApiParameter.QUERY,
                required=False,
                description="End of the date range (inclusive).",
            ),
            OpenApiParameter(
                name="client",
                type=OpenApiTypes.STR,
                location=OpenApiParameter.QUERY,
                required=False,
                description="Filter by one or more client user IDs. Use CSV for multiple values, e.g. 1,2,3.",
            ),
            OpenApiParameter(
                name="company",
                type=OpenApiTypes.INT,
                location=OpenApiParameter.QUERY,
                required=False,
                description="Filter by company ID (via the client's company).",
            ),
            OpenApiParameter(
                name="project",
                type=OpenApiTypes.STR,
                location=OpenApiParameter.QUERY,
                required=False,
                description="Filter by one or more project IDs. Use CSV for multiple values, e.g. 1,2,3.",
            ),
        ]
    )
    @decorators.action(methods=["get"], detail=False, url_path="production-timeline")
    def production_timeline(self, request, *args, **kwargs):
        """Customer orders whose own dates or any linked PO/shipment date
        intersects the requested date range.

        When pagination is disabled (``?paginate=false``) the date range is
        required and may span at most one month, to bound the response size.
        """
        start_date = parse_date(request.query_params.get("start_date") or "")
        end_date = parse_date(request.query_params.get("end_date") or "")

        if start_date and end_date and end_date < start_date:
            raise ValidationError(
                {"end_date": "end_date must be on or after start_date."}
            )

        def parse_csv_ids(param_name):
            ids = []
            invalid_values = []
            for value in request.query_params.getlist(param_name):
                for raw_value in value.split(","):
                    raw_value = raw_value.strip()
                    if not raw_value:
                        continue
                    try:
                        ids.append(int(raw_value))
                    except ValueError:
                        invalid_values.append(raw_value)

            if invalid_values:
                raise ValidationError(
                    {param_name: "Expected comma-separated integer IDs."}
                )
            return list(dict.fromkeys(ids))

        client_ids = parse_csv_ids("client")
        company_id = request.query_params.get("company")
        project_ids = parse_csv_ids("project")

        def scope_queryset(qs, *, client_lookups, company_lookups, project_lookups):
            if client_ids:
                q = Q()
                for lookup in client_lookups:
                    q |= Q(**{f"{lookup}__in": client_ids})
                qs = qs.filter(q)
            if company_id is not None:
                q = Q()
                for lookup in company_lookups:
                    q |= Q(**{lookup: company_id})
                qs = qs.filter(q)
            if project_ids:
                q = Q()
                for lookup in project_lookups:
                    q |= Q(**{f"{lookup}__in": project_ids})
                qs = qs.filter(q)
            return qs

        linked_po_q = (
            Q(sale_order_id=OuterRef("pk"))
            | Q(tasks__customer_order_id=OuterRef("pk"))
            | Q(tasks__id=OuterRef("task_id"))
            | Q(items__client_order_item__order_id=OuterRef("pk"))
            | Q(vendor_services__customer_order_id=OuterRef("pk"))
        )
        linked_shipment_q = (
            Q(order_id=OuterRef("pk"))
            | Q(tasks__customer_order_id=OuterRef("pk"))
            | Q(tasks__id=OuterRef("task_id"))
        )

        po_subq = (
            POrder.objects.filter(linked_po_q)
            .distinct()
            .annotate(
                data=JSONObject(
                    id=F("id"),
                    code=F("code"),
                    order_date=F("order_date"),
                    due_date=F("due_date"),
                    delivery_date=F("delivered_at__date"),
                    status=F("status"),
                    task=Case(
                        When(
                            task__isnull=False,
                            then=JSONObject(
                                id=F("task__id"),
                                name=F("task__name"),
                            ),
                        ),
                        default=None,
                    ),
                )
            )
            .values("data")
        )

        shp_subq = (
            Shipment.objects.filter(linked_shipment_q)
            .distinct()
            .annotate(
                data=JSONObject(
                    id=F("id"),
                    order_date=F("order_date"),
                    due_date=F("due_date"),
                    delivery_date=F("delivered_at__date"),
                    status=F("status"),
                    task=Case(
                        When(
                            task__isnull=False,
                            then=JSONObject(
                                id=F("task__id"),
                                name=F("task__name"),
                            ),
                        ),
                        default=None,
                    ),
                )
            )
            .values("data")
        )

        qs = scope_queryset(
            COrder.objects.all(),
            client_lookups=["client_id", "tasks__project__client_id"],
            company_lookups=[
                "client__company_id",
                "tasks__project__client__company_id",
            ],
            project_lookups=["project_id", "tasks__project_id"],
        )

        if start_date and end_date:
            qs = qs.filter(
                Q(order_date__range=(start_date, end_date))
                | Q(desired_delivery_date__range=(start_date, end_date))
                | Q(delivered_at__date__range=(start_date, end_date))
                | Exists(
                    POrder.objects.filter(
                        linked_po_q,
                        Q(order_date__range=(start_date, end_date))
                        | Q(due_date__range=(start_date, end_date))
                        | Q(delivered_at__date__range=(start_date, end_date)),
                    )
                )
                | Exists(
                    Shipment.objects.filter(
                        linked_shipment_q,
                        Q(in_transit_at__date__range=(start_date, end_date))
                        | Q(delivered_at__date__range=(start_date, end_date)),
                    )
                )
            )

        qs = qs.annotate(
            _task=Case(
                When(
                    task__isnull=False,
                    then=JSONObject(
                        id=F("task__id"),
                        name=F("task__name"),
                    ),
                ),
                default=None,
            ),
            _client=Case(
                When(
                    client__isnull=False,
                    then=JSONObject(
                        id=F("client__id"),
                        name=F("client__name"),
                        company=Case(
                            When(
                                client__company__isnull=False,
                                then=JSONObject(
                                    id=F("client__company_id"),
                                    name=F("client__company__name"),
                                ),
                            ),
                            default=None,
                        ),
                    ),
                ),
                default=None,
            ),
            _purchase_orders=ArraySubquery(po_subq),
            _shipments=ArraySubquery(shp_subq),
            due_date=F("desired_delivery_date"),
            delivery_date=F("delivered_at__date"),
        ).values(
            "id",
            "code",
            "_task",
            "_client",
            "_purchase_orders",
            "_shipments",
            "order_date",
            "due_date",
            "delivery_date",
        )

        page = self.paginate_queryset(qs)
        serializer = self.get_serializer(page, many=True)
        return self.get_paginated_response(serializer.data)

    # ------------------------------------------------------------------
    # Recurrence ("Repeat" toggle)
    # ------------------------------------------------------------------

    def _get_task_recurrence(self, task, *, follow_source=False):
        recurrence = TaskRecurrence.objects.filter(template_task=task).first()
        if recurrence is None and follow_source and task.recurrence_source_id:
            recurrence = task.recurrence_source
        return recurrence

    @extend_schema(tags=["Task Recurrence"])
    @decorators.action(
        methods=["get", "post", "patch", "delete"],
        detail=True,
        url_path="recurrence",
    )
    def recurrence(self, request, pk=None, *args, **kwargs):
        """
        Manage the recurrence schedule of a task.

        - GET: current schedule (falls back to the schedule that generated
          this task if it is an instance)
        - POST: enable the "Repeat" toggle (create the schedule)
        - PATCH: update the schedule
        - DELETE: remove the schedule entirely
        """
        task = self.get_object()
        recurrence = self._get_task_recurrence(
            task, follow_source=request.method == "GET"
        )

        if request.method == "GET":
            if recurrence is None:
                return response.Response(
                    {"detail": "This task has no recurrence schedule."},
                    status=status.HTTP_404_NOT_FOUND,
                )
            return response.Response(self.get_serializer(recurrence).data)

        if request.method == "DELETE":
            if recurrence:
                recurrence.delete()
            return response.Response(status=status.HTTP_204_NO_CONTENT)

        context = {**self.get_serializer_context(), "template_task": task}
        if request.method == "POST" and recurrence is None:
            serializer = TaskRecurrenceSerializer(data=request.data, context=context)
            created = True
        else:
            if recurrence is None:
                return response.Response(
                    {"detail": "This task has no recurrence schedule."},
                    status=status.HTTP_404_NOT_FOUND,
                )
            serializer = TaskRecurrenceSerializer(
                recurrence, data=request.data, partial=True, context=context
            )
            created = False
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return response.Response(
            serializer.data,
            status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
        )

    def _recurrence_control(self, request, action_name):
        task = self.get_object()
        recurrence = self._get_task_recurrence(task, follow_source=True)
        if recurrence is None:
            return response.Response(
                {"detail": "This task has no recurrence schedule."},
                status=status.HTTP_404_NOT_FOUND,
            )
        getattr(recurrence, action_name)()
        return response.Response(self.get_serializer(recurrence).data)

    @extend_schema(tags=["Task Recurrence"], request=None)
    @decorators.action(methods=["post"], detail=True, url_path="recurrence/pause")
    def recurrence_pause(self, request, pk=None, *args, **kwargs):
        return self._recurrence_control(request, "pause")

    @extend_schema(tags=["Task Recurrence"], request=None)
    @decorators.action(methods=["post"], detail=True, url_path="recurrence/resume")
    def recurrence_resume(self, request, pk=None, *args, **kwargs):
        return self._recurrence_control(request, "resume")

    @extend_schema(tags=["Task Recurrence"], request=None)
    @decorators.action(methods=["post"], detail=True, url_path="recurrence/stop")
    def recurrence_stop(self, request, pk=None, *args, **kwargs):
        return self._recurrence_control(request, "stop")

    @extend_schema(tags=["Task Recurrence"])
    @decorators.action(methods=["get"], detail=True, url_path="recurrence/instances")
    def recurrence_instances(self, request, pk=None, *args, **kwargs):
        """Previous instances of this recurring task (dates and tracked hours)."""
        task = self.get_object()
        recurrence = self._get_task_recurrence(task, follow_source=True)
        if recurrence is None:
            return response.Response(
                {"detail": "This task has no recurrence schedule."},
                status=status.HTTP_404_NOT_FOUND,
            )
        qs = (
            Task.objects.filter(recurrence_source=recurrence)
            .exclude(pk=task.pk)
            .select_related("assignee")
            .order_by("-due_at", "-id")
        )
        page = self.paginate_queryset(qs)
        serializer = self.get_serializer(page, many=True)
        return self.get_paginated_response(serializer.data)

    @extend_schema(tags=["Task Recurrence"])
    @decorators.action(methods=["post"], detail=False, url_path="recurrence-preview")
    def recurrence_preview(self, request, *args, **kwargs):
        """
        Stateless schedule-picker preview. Returns the preview text
        ("This task will recur every other Monday starting Jul 14.") and the
        next few occurrence dates without saving anything.
        """
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        draft = TaskRecurrence(
            frequency=data["frequency"],
            starts_at=data["starts_at"],
            ends_at=data.get("ends_at"),
            interval=data.get("interval", 1),
            unit=data.get("unit"),
        )
        return response.Response(
            {
                "preview_text": recurrence_service.preview_for(draft),
                "upcoming_occurrences": recurrence_service.upcoming_occurrences(
                    draft, count=5
                ),
            }
        )


class ArchivedTaskViewSet(TaskViewSet):
    queryset = (
        TaskArchive.objects.select_related(
            "parent",
            "parent__project",
            "depends_on",
            "assignee",
            "assigned_by",
            "parent_version",
            "project",
            "customer_order",
            "purchase_order",
            "billing",
        )
        .prefetch_related("tagged_objects")
        .all()
        .annotate(
            count_subtasks=Count("subtasks"),
            count_completed_subtasks=Count(
                "subtasks",
                filter=Q(subtasks__status=TaskStatusChoices.COMPLETED),
            ),
            count_revisions=Count("revisions"),
        )
    )
    serializer_class = ArchivedTaskListSerializer
    action_querysets = {}
    action_serializers = {
        **TaskViewSet.action_serializers,
        "list": ArchivedTaskListSerializer,
    }
    http_method_names = ["get", "patch"]

    @decorators.action(methods=["patch"], detail=True, url_path="unarchive")
    def unarchive(self, request, pk=None, *args, **kwargs):
        task = self.get_object()

        project = Project._base_manager.get(pk=task.project_id)
        if project.status == "archived":
            return response.Response(
                {
                    "detail": "Cannot unarchive task because the associated project is archived."
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        task.status = TaskStatusChoices.PENDING
        task.archived_at = None
        task.save(update_fields=["status", "archived_at"])
        return response.Response({"id": task.id, "status": task.status})


class ProductionTaskPipeline(BaseModelViewSet):
    queryset = Project.objects.none()
    pagination_class = StandardCursorPagination
    # serializer_class = ProjectWiseTaskSerializer
    action_serializers = {
        "clientwise_tasks": ClientWiseTaskSerializer,
        "projectwise_tasks": ProjectWiseTaskSerializer,
    }
    http_method_names = ["get"]
    ordering = ["name"]
    ordering_fields = ["name", "total_tasks"]

    def get_clientwise_queryset(self):
        task_filter = (
            Q(customer_order__isnull=False)
            | Q(purchase_order__isnull=False)
            | Q(shipment__isnull=False)
        )
        user_task_filter = (
            Q(project__tasks__customer_order__isnull=False)
            | Q(project__tasks__purchase_order__isnull=False)
            | Q(project__tasks__shipment__isnull=False)
        )
        completed_user_task_filter = user_task_filter & Q(
            project__tasks__status=TaskStatusChoices.COMPLETED
        )

        task_qs = (
            Task.objects.filter(task_filter).select_related("project").order_by("id")
        )
        project_qs = (
            Project.objects.filter(
                Q(tasks__customer_order__isnull=False)
                | Q(tasks__purchase_order__isnull=False)
                | Q(tasks__shipment__isnull=False)
            )
            .distinct()
            .prefetch_related(
                Prefetch("tasks", queryset=task_qs, to_attr="clientwise_tasks")
            )
        )

        return (
            User.objects.filter(role=UserRoleChoices.CLIENT)
            .filter(user_task_filter)
            .distinct()
            .annotate(
                total_tasks=Count(
                    "project__tasks",
                    filter=user_task_filter,
                    distinct=True,
                ),
                completed_tasks=Count(
                    "project__tasks",
                    filter=completed_user_task_filter,
                    distinct=True,
                ),
            )
            .annotate(
                completion_percentage=Case(
                    When(total_tasks=0, then=Value(0.0)),
                    default=ExpressionWrapper(
                        100.0 * F("completed_tasks") / F("total_tasks"),
                        output_field=FloatField(),
                    ),
                    output_field=FloatField(),
                )
            )
            .prefetch_related(
                Prefetch(
                    "project_set",
                    queryset=project_qs,
                    to_attr="clientwise_projects",
                )
            )
            .order_by("name")
        )

    def get_projectwise_queryset(self):
        task_filter = (
            Q(customer_order__isnull=False)
            | Q(purchase_order__isnull=False)
            | Q(shipment__isnull=False)
        )
        project_task_filter = (
            Q(tasks__customer_order__isnull=False)
            | Q(tasks__purchase_order__isnull=False)
            | Q(tasks__shipment__isnull=False)
        )
        completed_project_task_filter = project_task_filter & Q(
            tasks__status=TaskStatusChoices.COMPLETED
        )
        task_qs = (
            Task.objects.filter(task_filter).select_related("project").order_by("id")
        )

        return (
            Project.objects.filter(project_task_filter)
            .distinct()
            .annotate(
                total_tasks=Count("tasks", filter=project_task_filter, distinct=True),
                completed_tasks=Count(
                    "tasks", filter=completed_project_task_filter, distinct=True
                ),
            )
            .annotate(
                completion_percentage=Case(
                    When(total_tasks=0, then=Value(0.0)),
                    default=ExpressionWrapper(
                        100.0 * F("completed_tasks") / F("total_tasks"),
                        output_field=FloatField(),
                    ),
                    output_field=FloatField(),
                )
            )
            .prefetch_related(
                Prefetch("tasks", queryset=task_qs, to_attr="projectwise_tasks")
            )
            .order_by("name")
        )

    @decorators.action(methods=["get"], detail=False, url_path="clientwise-tasks")
    def clientwise_tasks(self, request, *args, **kwargs):
        queryset = self.filter_queryset(self.get_clientwise_queryset())
        page = self.paginate_queryset(queryset)
        serializer = self.get_serializer(page, many=True)
        return self.get_paginated_response(serializer.data)

    @decorators.action(methods=["get"], detail=False, url_path="projectwise-tasks")
    def projectwise_tasks(self, request, *args, **kwargs):
        queryset = self.filter_queryset(self.get_projectwise_queryset())
        page = self.paginate_queryset(queryset)
        serializer = self.get_serializer(page, many=True)
        return self.get_paginated_response(serializer.data)


class TimeTrackerViewSet(BaseModelViewSet):
    queryset = TimeTracker.objects.select_related(
        "user",
        "task",
    ).order_by("-created_at")
    serializer_class = TimeTrackerSerializer
    filterset_class = TimeTrackerFilterSet
    filter_backends = [
        DjangoFilterBackend,
    ]
    ordering = ["-created_at"]
    ordering_fields = [
        "created_at",
        "date",
        "total_duration",
    ]
    search_fields = [
        "user__name",
        "task__name",
    ]

    def list(self, request, *args, **kwargs):
        from ai_agents.services.time_review import auto_resolve_time_review_for_user

        if request.user.is_authenticated:
            auto_resolve_time_review_for_user(
                request.user,
                method="human",
                note="time tracker list visited",
            )
        return super().list(request, *args, **kwargs)
