from django.urls import path
from rest_framework.routers import DefaultRouter

from project.views import (
    ArchivedProjectViewSet,
    DecorationMethodViewSet,
    MerchItemBrandSuggestionViewSet,
    MerchItemViewSet,
    MerchandiseOrderViewSet,
    ProjectProposalViewSet,
    ProjectStageTemplateViewSet,
    ProjectStageViewSet,
    ProjectViewSet,
    TaskViewSet,
    ArchivedTaskViewSet,
    WorkTypeViewSet,
    SectionViewSet,
)

from project.views.catalog import DeliveryMethodViewSet
from project.views.project import ProjectAdditionalFeeViewSet
from project.views.task import (
    ProductionTaskPipeline,
    TimeTrackerViewSet,
)
from project.views.workload import WorkloadViewSet
from project.views.opportunity_intake import OpportunityIntakeView


app_name = "project"


router = DefaultRouter()

router.register("projects", ProjectViewSet, basename="project")
router.register("tasks", TaskViewSet, basename="task")
router.register(
    "production-task-pipeline",
    ProductionTaskPipeline,
    basename="production-task-pipeline",
)
router.register("archived-tasks", ArchivedTaskViewSet, basename="task-archive")
router.register("archived-projects", ArchivedProjectViewSet, basename="project-archive")
router.register(
    "merchandise-orders", MerchandiseOrderViewSet, basename="merchandise-order"
)
router.register(
    "project-proposals", ProjectProposalViewSet, basename="project-proposal"
)
router.register("sections", SectionViewSet, basename="section")
router.register("time-tracker", TimeTrackerViewSet, basename="time-tracker")
router.register("catalog/work-types", WorkTypeViewSet, basename="work-type")
router.register("catalog/merch-items", MerchItemViewSet, basename="merch-item")
router.register(
    "catalog/decoration-methods", DecorationMethodViewSet, basename="decoration-method"
)
router.register(
    "catalog/delivery-methods", DeliveryMethodViewSet, basename="delivery-method"
)
router.register(
    "additional-fees", ProjectAdditionalFeeViewSet, basename="project-additional-fee"
)
router.register("project-stages", ProjectStageViewSet, basename="project-stage")
router.register(
    "project-stage-templates",
    ProjectStageTemplateViewSet,
    basename="project-stage-template",
)
router.register("workload", WorkloadViewSet, basename="workload")

urlpatterns = router.urls + [
    path("opportunities/intake/", OpportunityIntakeView.as_view(), name="opportunity-intake"),
]
