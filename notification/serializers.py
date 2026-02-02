from rest_framework import serializers
from app.utils.serializers import BaseModelSerializer, ContentTypeByNameSerializer
from notification.models import Notification


class NotificationSerializer(BaseModelSerializer):
    content_type = ContentTypeByNameSerializer()
    is_read = serializers.BooleanField(read_only=True)

    class Meta:
        model = Notification
        exclude = ["recipients"]
        ignore_always_exclude_fields = ["created_at"]

