from django.urls import path
from rest_framework.routers import DefaultRouter

from project.views import (
    DecorationMethodViewSet,
    MerchItemBrandSuggestionViewSet,
    MerchItemViewSet,
    MerchandiseOrderViewSet,
    ProjectProposalViewSet,
    ProjectViewSet,
    TaskViewSet,
    WorkTypeViewSet,
)

from project.views.import_excel import BulkExcelImportView, ExcelImportView


app_name = "project"


router = DefaultRouter()

router.register("projects", ProjectViewSet, basename="project")
router.register(
    "merchandise-orders", MerchandiseOrderViewSet, basename="merchandise-order"
)
router.register(
    "project-proposals", ProjectProposalViewSet, basename="project-proposal"
)
router.register("catalog/work-types", WorkTypeViewSet, basename="work-type")
router.register("tasks", TaskViewSet, basename="task")


urlpatterns = [
    path("import/excel/", ExcelImportView.as_view(), name="import-excel"),
    path("import/excel/bulk/", BulkExcelImportView.as_view(), name="import-excel-bulk"),
] + router.urls
