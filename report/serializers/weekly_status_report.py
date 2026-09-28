from app.utils.serializers import BaseModelSerializer, ContentTypeByNameSerializer
from project.serializers.task import TaskMiniSerializer
from report.models import WeeklyStatusReport, WeeklyStatusReportItem


class WeeklyStatusReportItemSerializer(BaseModelSerializer):
    content_type = ContentTypeByNameSerializer(read_only=True)
    content_object = TaskMiniSerializer(read_only=True)

    class Meta:
        model = WeeklyStatusReportItem
        fields = "__all__"


class WeeklyStatusReportSerializer(BaseModelSerializer):
    class Meta:
        model = WeeklyStatusReport
        fields = "__all__"
