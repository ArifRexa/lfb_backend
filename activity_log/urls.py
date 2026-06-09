from rest_framework.routers import DefaultRouter

from activity_log.views import ActivityLogViewSet

app_name = "activity_log"

router = DefaultRouter()
router.register(r"activities", ActivityLogViewSet, basename="activity-log")

urlpatterns = router.urls
