import datetime

from rest_framework import status
from rest_framework.response import Response

from app.utils.views import BaseModelViewSet
from report.filters import WeeklyStatusReportFilter, WeeklyStatusReportItemFilter
from report.models import WeeklyStatusReport, WeeklyStatusReportItem
from report.serializers.weekly_status_report import (
    WeeklyStatusReportItemSerializer,
    WeeklyStatusReportSerializer,
)


class WeeklyStatusReportViewSet(BaseModelViewSet):
    filterset_class = WeeklyStatusReportFilter
    queryset = WeeklyStatusReport.objects.prefetch_related(
        "items",
        "items__task",
        "items__content_type",
    )
    serializer_class = WeeklyStatusReportSerializer

    def create(self, request, *args, **kwargs):
        start = request.data.get("start_date") or None
        end = request.data.get("end_date") or None
        start_date = datetime.date.fromisoformat(start) if start else None
        end_date = datetime.date.fromisoformat(end) if end else None
        report = WeeklyStatusReport.generate_weekly_status_report(start_date, end_date)
        report = self.get_queryset().get(pk=report.pk)
        serializer = self.get_serializer(report)
        return Response(serializer.data, status=status.HTTP_201_CREATED)


class WeeklyStatusReportItemViewSet(BaseModelViewSet):
    filterset_class = WeeklyStatusReportItemFilter
    queryset = WeeklyStatusReportItem.objects.prefetch_related(
        "task",
        "content_type",
    )
    serializer_class = WeeklyStatusReportItemSerializer
