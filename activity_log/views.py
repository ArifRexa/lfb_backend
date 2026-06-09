from app.utils.pagination import StandardLimitOffsetPagination
from app.utils.views import BaseModelViewSet
from activity_log.filters import ActivityLogFilterSet
from activity_log.models import ActivityLog
from activity_log.serializers import ActivityLogSerializer


class ActivityLogViewSet(BaseModelViewSet):
    serializer_class = ActivityLogSerializer
    pagination_class = StandardLimitOffsetPagination
    filterset_class = ActivityLogFilterSet
    http_method_names = ["get", "head", "options"]

    def get_queryset(self):
        return (
            ActivityLog.objects.select_related("actor", "content_type")
            .order_by("-created_at")
        )
