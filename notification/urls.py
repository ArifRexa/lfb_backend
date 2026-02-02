from rest_framework.routers import DefaultRouter

from notification.views import NotificationViewSet


app_name = "notification"

router = DefaultRouter()
router.register(r"notifications", NotificationViewSet, basename="notification")

urlpatterns = router.urls
