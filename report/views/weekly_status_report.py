from app.utils.views import BaseModelViewSet
from report.models import WeeklyStatusReport
from report.serializers import WeeklyStatusReportSerializer


class WeeklyStatusReportViewSet(BaseModelViewSet):
    queryset = WeeklyStatusReport.objects.all()
    serializer_class = WeeklyStatusReportSerializer
