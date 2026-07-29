from rest_framework.routers import DefaultRouter

from report.views import (
    ProposalPipelineReportViewSet,
    VerticalProfitabilityReportViewSet,
    WeeklyStatusReportViewSet,
)

app_name = "report"


router = DefaultRouter()
router.register(
    r"weekly-status-reports",
    WeeklyStatusReportViewSet,
    basename="weekly-status-reports",
)
router.register(
    r"vertical-profitability",
    VerticalProfitabilityReportViewSet,
    basename="vertical-profitability",
)
router.register(
    r"proposal-pipeline",
    ProposalPipelineReportViewSet,
    basename="proposal-pipeline",
)
# router.register(
#     r"team-utilization",
#     TeamUtilizationReportViewSet,
#     basename="team-utilization",
# )

urlpatterns = router.urls
