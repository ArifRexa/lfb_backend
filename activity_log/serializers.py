from app.utils.serializers import BaseModelSerializer
from activity_log.models import ActivityLog

class ActivityLogSerializer(BaseModelSerializer):
    class Meta:
        model = ActivityLog
        fields = (
            "id",
            "event_type",
            "message",
            "created_at",
        )