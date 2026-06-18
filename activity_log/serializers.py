from app.utils.serializers import BaseModelSerializer, ContentTypeByNameSerializer
from activity_log.models import ActivityLog
from user.serializers import UserBasicInfoSerializer


class ActivityLogSerializer(BaseModelSerializer):
    actor = UserBasicInfoSerializer(read_only=True)
    content_type = ContentTypeByNameSerializer(read_only=True)

    class Meta:
        model = ActivityLog
        fields = (
            "id",
            "actor",
            "activity_type",
            "message",
            "content_type",
            "object_id",
            "metadata",
            "created_at",
        )
        ignore_always_exclude_fields = ["created_at"]
