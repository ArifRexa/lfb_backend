from django.db.models import Prefetch
from rest_framework import status
from rest_framework.decorators import action
from rest_framework.response import Response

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

    @action(detail=False, methods=["post"], url_path="bulk-create")
    def bulk_create(self, request):
        serializer = self.get_serializer(data=request.data, many=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data, status=status.HTTP_201_CREATED)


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
