"""Vertical profitability report API views."""

from rest_framework.response import Response

from app.utils.views import BaseModelViewSet
from project.models import Project
from report.serializers.vertical_profitability import (
    VerticalProfitabilityReportSerializer,
)
from report.services.vertical_profitability import (
    build_vertical_profitability_report,
)


class VerticalProfitabilityReportViewSet(BaseModelViewSet):
    """Return the five vertical summaries and their project drill-downs."""

    serializer_class = VerticalProfitabilityReportSerializer
    http_method_names = ["get", "head", "options"]
    pagination_class = None
    queryset = Project.objects.none()

    def list(self, request, *args, **kwargs):
        serializer = self.get_serializer(
            build_vertical_profitability_report(),
            many=True,
        )
        return Response(serializer.data)
