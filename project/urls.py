from rest_framework.routers import DefaultRouter

from project.views import ProjectViewSet


app_name = "project"


router = DefaultRouter()

router.register("projects", ProjectViewSet, basename="project")

urlpatterns = router.urls
