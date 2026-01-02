from django.urls import path
from rest_framework.routers import DefaultRouter

from project.views import (
    ArchivedProjectViewSet,
    DecorationMethodViewSet,
    MerchItemBrandSuggestionViewSet,
    MerchItemViewSet,
    MerchandiseOrderViewSet,
    ProjectProposalViewSet,
    ProjectViewSet,
    TaskViewSet,
    ArchivedTaskViewSet,
    WorkTypeViewSet,
)

from project.views.catalog import DeliveryMethodViewSet
from project.views.import_excel import BulkExcelImportView, ExcelImportView


app_name = "project"


router = DefaultRouter()

router.register("projects", ProjectViewSet, basename="project")
router.register("tasks", TaskViewSet, basename="task")
router.register("archived-tasks", ArchivedTaskViewSet, basename="task-archive")
router.register("archived-projects", ArchivedProjectViewSet, basename="project-archive")
router.register(
    "merchandise-orders", MerchandiseOrderViewSet, basename="merchandise-order"
)
router.register(
    "project-proposals", ProjectProposalViewSet, basename="project-proposal"
)
router.register("catalog/work-types", WorkTypeViewSet, basename="work-type")
router.register("catalog/merch-items", MerchItemViewSet, basename="merch-item")
router.register(
    "catalog/decoration-methods", DecorationMethodViewSet, basename="decoration-method"
)
router.register(
    "catalog/delivery-methods", DeliveryMethodViewSet, basename="delivery-method"
)

urlpatterns = [
    path("import/excel/", ExcelImportView.as_view(), name="import-excel"),
    path("import/excel/bulk/", BulkExcelImportView.as_view(), name="import-excel-bulk"),
] + router.urls
