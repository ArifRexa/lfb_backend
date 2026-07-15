from app.utils.serializers import BaseModelSerializer, ContentTypeByNameSerializer
from report.models import (
    WeeklyStatusReport,
    WeeklyStatusReportItem,
    WeeklyStatusReportSection,
)


class WeeklyStatusReportItemSerializer(BaseModelSerializer):
    content_type = ContentTypeByNameSerializer()

    class Meta:
        model = WeeklyStatusReportItem
        fields = "__all__"


class WeeklyStatusReportSectionSerializer(BaseModelSerializer):
    items = WeeklyStatusReportItemSerializer(many=True)

    class Meta:
        model = WeeklyStatusReportSection
        fields = "__all__"


class WeeklyStatusReportSerializer(BaseModelSerializer):
    sections = WeeklyStatusReportSectionSerializer(many=True)

    class Meta:
        model = WeeklyStatusReport
        fields = "__all__"
