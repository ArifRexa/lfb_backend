from app.utils.serializers import BaseModelSerializer, ContentTypeByNameSerializer
from project.serializers.task import TaskMiniSerializer
from report.models import WeeklyStatusReport, WeeklyStatusReportItem


class WeeklyStatusReportItemSerializer(BaseModelSerializer):
    content_type = ContentTypeByNameSerializer(read_only=True)

    representor_serializers = {
        "task": TaskMiniSerializer,
    }

    class Meta:
        model = WeeklyStatusReportItem
        fields = "__all__"

    def create(self, validated_data):
        report = WeeklyStatusReport.generate_weekly_status_report(
            start_date=validated_data.get("start_date"),
            end_date=validated_data.get("end_date"),
        )
        return report


class WeeklyStatusReportSerializer(BaseModelSerializer):
    class Meta:
        model = WeeklyStatusReport
        fields = "__all__"

    def create(self, validated_data):
        report = WeeklyStatusReport.generate_weekly_status_report(
            start_date=validated_data.get("start_date"),
            end_date=validated_data.get("end_date"),
        )
        return report
