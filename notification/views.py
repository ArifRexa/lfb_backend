from django.shortcuts import render

from app.utils.pagination import StandardLimitOffsetPagination
from app.utils.views import BaseModelViewSet
from notification.models import Notification
from notification.serializers import NotificationSerializer


class NotificationViewSet(BaseModelViewSet):
    queryset = Notification.objects.all().order_by("-created_at")
    serializer_class = NotificationSerializer
    pagination_class = StandardLimitOffsetPagination

    def get_queryset(self):
        return super().get_queryset().filter(recipients=self.request.user)
