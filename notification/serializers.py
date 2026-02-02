from rest_framework import serializers
from app.utils.serializers import BaseModelSerializer, ContentTypeByNameSerializer
from notification.models import Notification


class NotificationSerializer(BaseModelSerializer):
    content_type = ContentTypeByNameSerializer()
    is_read = serializers.SerializerMethodField()

    class Meta:
        model = Notification
        exclude = ["recipients"]
        ignore_always_exclude_fields = ["created_at"]

    def get_is_read(self, obj):
        request = self.context.get('request')
        if request and hasattr(request, 'user'):
            try:
                recipient = obj.notification_recipients.get(user=request.user)
                return recipient.read_at is not None
            except obj.notification_recipients.model.DoesNotExist:
                
                return False
        return False
