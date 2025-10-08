from app.utils.serializers import BaseModelSerializer, ContentTypeByNameSerializer
from notification.models import Notification


class NotificationSerializer(BaseModelSerializer):
    content_type = ContentTypeByNameSerializer()

    class Meta:
        model = Notification
        exclude = ["recipients"]
