from rest_framework.routers import DefaultRouter

from learning.views import LessonViewSet

app_name = "learning"

router = DefaultRouter()
router.register(r"lessons", LessonViewSet)


urlpatterns = router.urls
