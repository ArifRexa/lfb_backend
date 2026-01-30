from django.shortcuts import render
from rest_framework import decorators, response, status

from app.utils.pagination import StandardLimitOffsetPagination
from app.utils.views import BaseModelViewSet
from notification.models import Notification, NotificationRecipient
from notification.serializers import NotificationSerializer
from notification.filters import NotificationFilterSet


class NotificationViewSet(BaseModelViewSet):
    queryset = Notification.objects.all().order_by("-created_at")
    serializer_class = NotificationSerializer
    pagination_class = StandardLimitOffsetPagination
    filterset_class = NotificationFilterSet

    def get_queryset(self):
        return super().get_queryset().filter(recipients=self.request.user)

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
        # notification: Notification = self.get_object()
        # notification.mark_all_as_read(request.user)
        Notification.mark_all_as_read(request.user)
        return response.Response(
            {"message": "Notifications marked as read"}, status=status.HTTP_200_OK
        )

    @decorators.action(methods=["get"], detail=False, url_path="unread-count")
    def unread_count(self, request):
        """
        Return the count of unread notifications for the current user.
        """
        return response.Response(
            {
                "count": NotificationRecipient.objects.filter(
                    user=request.user, read_at__isnull=True
                ).count()
            },
            status=status.HTTP_200_OK,
        )
