from rest_framework.routers import DefaultRouter

from report.views import (
    MerchSalesRestockReportViewSet,
    PipelineMetricsReportViewSet,
    VerticalProfitabilityReportViewSet,
    WeeklyStatusReportViewSet,
)
from report.views.weekly_status_report import WeeklyStatusReportItemViewSet

app_name = "report"


router = DefaultRouter()

router.register(
    r"vertical-profitability",
    VerticalProfitabilityReportViewSet,
    basename="vertical-profitability",
)
router.register(
    r"pipeline-metrics",
    PipelineMetricsReportViewSet,
    basename="pipeline-metrics",
)
router.register(
    r"merch-sales-restock",
    MerchSalesRestockReportViewSet,
    basename="merch-sales-restock",
)
router.register(
    r"weekly-status-reports",
    WeeklyStatusReportViewSet,
    basename="weekly-status-report",
)
router.register(
    r"weekly-status-report-items",
    WeeklyStatusReportItemViewSet,
    basename="weekly-status-report-item",
)
# router.register(
#     r"team-utilization",
#     TeamUtilizationReportViewSet,
#     basename="team-utilization",
# )

urlpatterns = router.urls
