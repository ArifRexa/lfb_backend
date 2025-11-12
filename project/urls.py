from rest_framework.routers import DefaultRouter

from project.views import (
    MerchandiseOrderViewSet,
    ProjectProposalViewSet,
    ProjectViewSet,
    TaskViewSet,
)
from project.views.catalog import MerchItemViewSet, WorkTypeViewSet


app_name = "project"


router = DefaultRouter()

router.register("projects", ProjectViewSet, basename="project")
router.register(
    "merchandise-orders", MerchandiseOrderViewSet, basename="merchandise-order"
)
router.register(
    "project-proposals", ProjectProposalViewSet, basename="project-proposal"
)
router.register("tasks", TaskViewSet, basename="task")
router.register("catalog/work-types", WorkTypeViewSet, basename="work-type")
urlpatterns = router.urls
