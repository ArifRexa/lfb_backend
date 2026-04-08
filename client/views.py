from datetime import timedelta
from django.utils import timezone


from django.contrib.auth import get_user_model
from django.db.models import (
    F,
    Q,
    Count,
    Case,
    When,
    IntegerField,
    Value,
    ExpressionWrapper,
    Sum,
    FloatField,
)
from django.db.models.functions import Extract, Round
from rest_framework import decorators, viewsets
from rest_framework.authentication import TokenAuthentication
from rest_framework_simplejwt.authentication import JWTAuthentication
from rest_framework.response import Response
from rest_framework.viewsets import ViewSet
from app.utils.views import BaseListView, BaseModelViewSet, ExportMixin
from client.filters import (
    BrandKitFilterSet,
    OrderFilterSet,
    OrderItemFilterSet,
    ShipmentFilterSet,
)
from client.models import BrandKit, Order, OrderItem, Shipment
from client.serializers import (
    BrandKitSerializer,
    OrderSerializer,
    ClientDetailsSerializer,
    ShipmentSerializer,
)
from client.serializers import OrderItemSerializer
from project.constants import TaskStatusChoices
from project.models import Task, Project
from project.serializers import TaskSerializer
from user.constants import UserRoleChoices
from user.models import User
from user.serializers import UserBasicInfoSerializer

from django.utils.timezone import now

User = get_user_model()


class BrandKitViewSet(BaseModelViewSet):
    serializer_class = BrandKitSerializer
    queryset = BrandKit.objects.all()
    filterset_class = BrandKitFilterSet
    authentication_classes = [TokenAuthentication, JWTAuthentication]


class OrderViewSet(BaseModelViewSet):
    serializer_class = OrderSerializer
    queryset = (
        Order.objects.select_related("client")
        .prefetch_related("staffs", "items", "items__product")
        .all()
    )
    filterset_class = OrderFilterSet

    @decorators.action(detail=False, methods=["get"], url_path="export/xlsx")
    def export_xlsx(self, request):
        queryset = self.filter_queryset(self.get_queryset()).annotate(
            items_count=Count("items", distinct=True)
        )
        return ExportMixin.export_xlsx(
            self,
            request=request,
            queryset=queryset,
            columns=[
                "id",
                "client__name",
                "project__name",
                "status",
                "pending_at",
                "items_count",
            ],
            rename_columns={
                "id": "ID",
                "client__name": "Client",
                "project__name": "Project",
                "status": "Status",
                "pending_at": "Time",
                "items_count": "Items Count",
            },
            ordered_column=[
                "id"
            ],
            filename=f"Orders-{timezone.now()}",
        )


class OrderItemViewSet(BaseModelViewSet):
    serializer_class = OrderItemSerializer
    queryset = (
        OrderItem.objects.annotate(order_code=F("order__code"))
        .select_related("order", "product", "order__client", "order__project")
        .all()
    )
    filterset_class = OrderItemFilterSet
    http_method_names = ["get", "head", "options"]  # Limit to read-only operations


class ActionRequiredTaskViewSet(BaseModelViewSet):
    http_method_names = ["get"]
    queryset = Task.objects.annotate(
        count_subtasks=Count("subtasks"),
        count_completed_subtasks=Count(
            "subtasks",
            filter=Q(subtasks__status=TaskStatusChoices.COMPLETED),
        ),
        count_revisions=Count("revisions"),
    ).all()
    serializer_class = TaskSerializer
    ordering = ["-review_at"]

    def get_queryset(self):
        user = self.request.user

        client_filter = Q(project__client=user) | Q(parent__project__client=user)
        review_filter = Q(parent__isnull=False, status=TaskStatusChoices.REVIEW) | Q(
            parent__isnull=True,
            status=TaskStatusChoices.REVIEW,
            count_subtasks=0,
        )
        return self.queryset.filter(client_filter).filter(review_filter)


class ClientReportsViewSetMixin(ExportMixin):
    report_querysets = {
        "get_project_time_tracking": (
            User.objects.filter(role="client")
            .values("id")
            .annotate(
                name=F("name"),
                total_tasks_elapsed_time=(
                    Sum(
                        "project__tasks__timer_elapsed",
                        filter=Q(project__tasks__is_timer_running=False)
                        & Q(project__tasks__is_timer_billable=True),
                        default=timedelta(0),
                    )
                ),
                total_subtask_elapsed_time=(
                    Sum(
                        "project__tasks__subtasks__timer_elapsed",
                        filter=Q(project__tasks__subtasks__is_timer_running=False)
                        & Q(project__tasks__is_timer_billable=True),
                        default=timedelta(0),
                    )
                ),
                total_revision_elapsed_time=(
                    Sum(
                        "project__tasks__revisions__timer_elapsed",
                        filter=Q(project__tasks__revisions__is_timer_running=False)
                        & Q(project__tasks__is_timer_billable=True),
                        default=timedelta(0),
                    )
                ),
            )
            .annotate(
                total_duration=F("total_tasks_elapsed_time")
                + F("total_subtask_elapsed_time")
                + F("total_revision_elapsed_time"),
                total_tasks_elapsed_hour=Round(
                    ExpressionWrapper(
                        Extract("total_tasks_elapsed_time", "epoch") / Value(3600.0),
                        output_field=FloatField(),
                    ),
                    2,
                ),
                total_subtask_elapsed_hour=Round(
                    ExpressionWrapper(
                        Extract("total_subtask_elapsed_time", "epoch") / Value(3600.0),
                        output_field=FloatField(),
                    ),
                    2,
                ),
                total_revision_elapsed_hour=Round(
                    ExpressionWrapper(
                        Extract("total_revision_elapsed_time", "epoch") / Value(3600.0),
                        output_field=FloatField(),
                    ),
                    2,
                ),
                total_elapsed_hour=Round(
                    ExpressionWrapper(
                        Extract("total_duration", "epoch") / Value(3600.0),
                        output_field=FloatField(),
                    ),
                    2,
                ),
            )
            .order_by("-total_elapsed_hour")
        )
    }

    @decorators.action(
        methods=["get"], detail=False, url_path="reports/projects-time-tracking"
    )
    def get_project_time_tracking(self, request):
        # returns total project hour per client

        return Response(self.report_querysets.get("get_project_time_tracking"))

    @decorators.action(
        methods=["get"],
        detail=False,
        url_path="reports/projects-time-tracking/export/xlsx",
    )
    def export_project_time_tracking(self, request):
        qs = self.report_querysets.get("get_project_time_tracking")
        return ExportMixin.export_xlsx(
            self,
            request=request,
            queryset=qs,
            columns=[
                "id",
                "name",
                "total_tasks_elapsed_hour",
                "total_subtask_elapsed_hour",
                "total_revision_elapsed_hour",
                "total_elapsed_hour",
            ],
            rename_columns={
                "id": "Client ID",
                "name": "Client Name",
                "total_tasks_elapsed_hour": "Task Hours",
                "total_subtask_elapsed_hour": "Subtask Hours",
                "total_revision_elapsed_hour": "Revision Hours",
                "total_elapsed_hour": "Total Hours",
            },
            ordered_column=[
                "id",
                "name",
                "total_tasks_elapsed_hour",
                "total_subtask_elapsed_hour",
                "total_revision_elapsed_hour",
                "total_elapsed_hour",
            ],
            filename=f"Client-Project Time Tracking Report {now()}",
        )


class ClientViewSet(BaseModelViewSet, ClientReportsViewSetMixin):
    queryset = User.objects.filter(role=UserRoleChoices.CLIENT)

    @decorators.action(detail=True, methods=["get"], url_path="summary")
    def summary(self, request, pk=None):
        instance = self.get_object()
        client_serializer = UserBasicInfoSerializer(
            instance, context={"request": request}
        )

        # 1 Request: Get all task stats at once
        task_stats = Task.objects.filter(project__client=instance).aggregate(
            total_tasks=Count("id"),
            top_level_tasks=Count(
                Case(When(parent__isnull=True, then=1), output_field=IntegerField())
            ),
            pending_tasks=Count(
                Case(
                    When(parent__isnull=True, status=TaskStatusChoices.PENDING, then=1),
                    output_field=IntegerField(),
                )
            ),
            in_progress_tasks=Count(
                Case(
                    When(
                        parent__isnull=True,
                        status=TaskStatusChoices.IN_PROGRESS,
                        then=1,
                    ),
                    output_field=IntegerField(),
                )
            ),
            awaiting_approval_tasks=Count(
                Case(
                    When(
                        parent__isnull=True,
                        status=TaskStatusChoices.AWAITING_APPROVAL,
                        then=1,
                    ),
                    output_field=IntegerField(),
                )
            ),
            review_tasks=Count(
                Case(
                    When(parent__isnull=True, status=TaskStatusChoices.REVIEW, then=1),
                    output_field=IntegerField(),
                )
            ),
            completed_tasks=Count(
                Case(
                    When(
                        parent__isnull=True, status=TaskStatusChoices.COMPLETED, then=1
                    ),
                    output_field=IntegerField(),
                )
            ),
        )

        # 1 Request: Get project count
        project_count = Project.objects.filter(client=instance).count()

        # 1 Request: Get order count
        order_count = Order.objects.filter(client=instance).count()

        summary_data = {
            "client_info": client_serializer.data,
            "project_count": project_count,
            "order_count": order_count,
            "task_summary": task_stats,  # Use the aggregated dictionary directly
        }

        return Response(summary_data)


class ShipmentViewSet(BaseModelViewSet):
    serializer_class = ShipmentSerializer
    queryset = (
        Shipment.objects.select_related(
            "ship_from_address", "ship_to_address", "return_to_address"
        )
        .prefetch_related()
        .all()
    )
    search_fields = [
        "id",
        "tracking_number",
        "order",
    ]
    filterset_class = ShipmentFilterSet

    @decorators.action(
        detail=False, methods=["get", "post"], url_path="shipstation-tracking-webhook"
    )
    def shipstation_tracking_webhook(self, request, *args, **kwargs):
        data = request.data
        resource_type = data.get("resource_type")
        if resource_type == "TRACK_EVENT_V2":
            body = data.get("data", {})
            tracking_number = body.get("tracking_number")
            status = body.get("status_description")
            status_description = body.get("status_detail_description")

            shipments = Shipment.objects.filter(tracking_number=tracking_number).update(
                status=status,
                status_description=status_description,
            )
        return Response({"detail": "Webhook processed"})
