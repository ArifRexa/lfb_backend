from rest_framework.routers import DefaultRouter

from project.views import MerchandiseOrderViewSet, ProjectViewSet, TaskViewSet


app_name = "project"


router = DefaultRouter()

router.register("projects", ProjectViewSet, basename="project")
router.register(
    "merchandise-orders", MerchandiseOrderViewSet, basename="merchandise-order"
)
router.register("tasks", TaskViewSet, basename="task")
urlpatterns = router.urls
