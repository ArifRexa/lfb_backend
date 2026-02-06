from django.shortcuts import render
from rest_framework import decorators, response, status
from django.db.models import Exists, OuterRef, Q, Case, When, BooleanField, Count
from app.utils.pagination import StandardLimitOffsetPagination
from app.utils.views import BaseModelViewSet
from notification.models import Notification, NotificationRecipient
from notification.serializers import NotificationSerializer
from notification.filters import NotificationFilterSet


class NotificationViewSet(BaseModelViewSet):
    serializer_class = NotificationSerializer
    pagination_class = StandardLimitOffsetPagination
    filterset_class = NotificationFilterSet

    def get_queryset(self):
        user = self.request.user

        return (
            Notification.objects.filter(notification_recipients__user=user)
            .annotate(
                is_read=Case(
                    When(
                        Q(notification_recipients__read_at__isnull=False)
                        & Q(notification_recipients__user=user),
                        then=True,
                    ),
                    default=False,
                    output_field=BooleanField(),
                )
            )
            .select_related("content_type")
            .order_by("-created_at")
            .distinct()
        )

    @decorators.action(methods=["post"], detail=True, url_path="mark-as-read")
    def mark_as_read(self, request, pk=None):
        notification: Notification = self.get_object()
        notification.mark_as_read(request.user)
        return response.Response(
            {"message": "Notification marked as read"}, status=status.HTTP_200_OK
        )

    @decorators.action(methods=["post"], detail=False, url_path="mark-all-as-read")
    def mark_all_as_read(self, request):
        """
        Mark all notifications for the current user as read.
        """
        Notification.mark_all_as_read(request.user)
        return response.Response(
            {"message": "Notifications marked as read"}, status=status.HTTP_200_OK
        )

    @decorators.action(methods=["get"], detail=False, url_path="count-summary")
    def count_summary(self, request):
        """
        Return a summary of notification counts for the current user.
        """
        qs = NotificationRecipient.objects.filter(user=request.user)

        summary = qs.aggregate(
            all=Count("id"),
            unread=Count("id", filter=Q(read_at__isnull=True)),
            read=Count("id", filter=Q(read_at__isnull=False)),
        )

        return response.Response(summary, status=status.HTTP_200_OK)
