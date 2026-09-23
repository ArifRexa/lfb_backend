from django.db.models import Prefetch

from app.utils.views import BaseModelViewSet
from project.filters import ProjectStageFilterSet, ProjectStageTemplateFilterSet
from project.models import ProjectStage, ProjectStageTemplate
from project.serializers.project_stage import (
    ProjectStageSerializer,
    ProjectStageTemplateSerializer,
)


class ProjectStageViewSet(BaseModelViewSet):
    queryset = ProjectStage.objects.select_related("project").order_by("ordering", "id")
    serializer_class = ProjectStageSerializer
    filterset_class = ProjectStageFilterSet


class ProjectStageTemplateViewSet(BaseModelViewSet):
    queryset = (
        ProjectStageTemplate.objects.select_related("work_type")
        .prefetch_related(
            Prefetch(
                "stages",
                queryset=ProjectStage.objects.order_by("ordering", "id"),
            )
        )
        .order_by("name")
    )
    serializer_class = ProjectStageTemplateSerializer
    filterset_class = ProjectStageTemplateFilterSet
