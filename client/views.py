from django.contrib.auth import get_user_model
from django.db.models import F, Q, Count, Case, When, IntegerField
from rest_framework import decorators, viewsets
from rest_framework.authentication import TokenAuthentication
from rest_framework_simplejwt.authentication import JWTAuthentication
from rest_framework.response import Response
from rest_framework.viewsets import ViewSet
from app.utils.views import BaseListView, BaseModelViewSet
from client.filters import BrandKitFilterSet, OrderFilterSet, OrderItemFilterSet
from client.models import BrandKit, Order, OrderItem
from client.serializers import (
    BrandKitSerializer,
    OrderSerializer,
    ClientDetailsSerializer,
)
from client.serializers import OrderItemSerializer
from project.constants import TaskStatusChoices
from project.models import Task, Project
from project.serializers import TaskSerializer
from user.models import User
from user.serializers import UserBasicInfoSerializer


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


class OrderItemViewSet(BaseModelViewSet):
    serializer_class = OrderItemSerializer
    queryset = (
        OrderItem.objects.annotate(order_code=F("order__code"))
        .select_related("order", "product", "order__client")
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


class ClientDetailsViewSet(ViewSet):
    """
    ViewSet to get summary details about a specific client
    """

    def get_object(self):
        """
        Get the client user object by primary key
        """
        pk = self.kwargs.get('pk')
        return User.objects.filter(role='client').get(pk=pk)

    @decorators.action(detail=True, methods=['get'], url_path='summary')
    def summary(self, request, pk=None):
        instance = self.get_object()
        client_serializer = UserBasicInfoSerializer(instance, context={'request': request})

        # 1 Request: Get all task stats at once
        task_stats = Task.objects.filter(project__client=instance).aggregate(
            total_tasks=Count('id'),
            top_level_tasks=Count(Case(When(parent__isnull=True, then=1), output_field=IntegerField())),
            pending_tasks=Count(Case(When(parent__isnull=True, status=TaskStatusChoices.PENDING, then=1), output_field=IntegerField())),
            in_progress_tasks=Count(Case(When(parent__isnull=True, status=TaskStatusChoices.IN_PROGRESS, then=1), output_field=IntegerField())),
            awaiting_approval_tasks=Count(Case(When(parent__isnull=True, status=TaskStatusChoices.AWAITING_APPROVAL, then=1), output_field=IntegerField())),
            review_tasks=Count(Case(When(parent__isnull=True, status=TaskStatusChoices.REVIEW, then=1), output_field=IntegerField())),
            completed_tasks=Count(Case(When(parent__isnull=True, status=TaskStatusChoices.COMPLETED, then=1), output_field=IntegerField())),
        )

        # 1 Request: Get project count
        project_count = Project.objects.filter(client=instance).count()

        # 1 Request: Get order count
        order_count = Order.objects.filter(client=instance).count()

        summary_data = {
            'client_info': client_serializer.data,
            'project_count': project_count,
            'order_count': order_count,
            'task_summary': task_stats  # Use the aggregated dictionary directly
        }

        return Response(summary_data)
    # def summary(self, request, pk=None):
    #     """
    #     Get a summary of client details without full project and order data
    #     """
    #     instance = self.get_object()

    #     # Get basic client info
    #     client_serializer = UserBasicInfoSerializer(instance, context={'request': request})

    #     # Get task summary only
    #     tasks = Task.objects.filter(project__client=instance)
    #     top_level_tasks = tasks.filter(parent__isnull=True)

    #     task_summary = {
    #         'total_tasks': tasks.count(),
    #         'top_level_tasks': top_level_tasks.count(),
    #         'pending_tasks': top_level_tasks.filter(status=TaskStatusChoices.PENDING).count(),
    #         'in_progress_tasks': top_level_tasks.filter(status=TaskStatusChoices.IN_PROGRESS).count(),
    #         'awaiting_approval_tasks': top_level_tasks.filter(status=TaskStatusChoices.AWAITING_APPROVAL).count(),
    #         'review_tasks': top_level_tasks.filter(status=TaskStatusChoices.REVIEW).count(),
    #         'completed_tasks': top_level_tasks.filter(status=TaskStatusChoices.COMPLETED).count(),
    #     }

    #     # Get project count
    #     project_count = Project.objects.filter(client=instance).count()

    #     # Get order count
    #     order_count = Order.objects.filter(client=instance).count()

    #     summary_data = {
    #         'client_info': client_serializer.data,
    #         'project_count': project_count,
    #         'order_count': order_count,
    #         'task_summary': task_summary
    #     }

    #     return Response(summary_data)
