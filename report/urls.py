from rest_framework.routers import DefaultRouter

from report.views import WeeklyStatusReportViewSet

app_name = "report"


router = DefaultRouter()
router.register(
    r"weekly-status-reports",
    WeeklyStatusReportViewSet,
    basename="weekly-status-reports",
)

urlpatterns = router.urls
