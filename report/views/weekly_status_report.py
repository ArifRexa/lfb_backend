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


class WeeklyStatusReportItemViewSet(BaseModelViewSet):
    filterset_class = WeeklyStatusReportItemFilter
    queryset = WeeklyStatusReportItem.objects.prefetch_related(
        "task",
        "content_type",
    )
    serializer_class = WeeklyStatusReportItemSerializer
