from django.db.models import Prefetch
from rest_framework import status
from rest_framework.decorators import action
from rest_framework.response import Response

from app.utils.views import BaseModelViewSet
from project.filters import ProjectStageFilterSet, ProjectStageTemplateFilterSet
from project.models import ProjectStage, ProjectStageTemplate
from project.serializers.project_stage import (
    ProjectStageListSerializer,
    ProjectStageSerializer,
    ProjectStageTemplateSerializer,
)


class ProjectStageViewSet(BaseModelViewSet):
    queryset = ProjectStage.objects.select_related("project").order_by("ordering", "id")
    serializer_class = ProjectStageSerializer
    filterset_class = ProjectStageFilterSet

    @action(
        detail=False,
        methods=["post"],
        url_path=r"(?P<project_id>\d+)/bulk-create",
    )
    def bulk_create(self, request, project_id=None):
        serializer = ProjectStageListSerializer(
            data=request.data,
            many=True,
            context=self.get_serializer_context(),
        )
        serializer.is_valid(raise_exception=True)
        stages = ProjectStageListSerializer.upsert(
            int(project_id), serializer.validated_data
        )
        return Response(
            ProjectStageListSerializer(stages, many=True).data,
            status=status.HTTP_201_CREATED,
        )

    @action(
        detail=False,
        methods=["patch"],
        url_path=r"(?P<project_id>\d+)/bulk-update",
    )
    def bulk_update(self, request, project_id=None):
        serializer = ProjectStageListSerializer(
            data=request.data,
            many=True,
            partial=True,
            context=self.get_serializer_context(),
        )
        serializer.is_valid(raise_exception=True)
        stages = ProjectStageListSerializer.upsert(
            int(project_id), serializer.validated_data
        )
        return Response(ProjectStageListSerializer(stages, many=True).data)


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
