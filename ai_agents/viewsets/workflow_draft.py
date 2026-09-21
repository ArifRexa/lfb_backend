"""B18 — WorkflowDraft soft thumbs-up REST endpoints."""

from __future__ import annotations

from drf_spectacular.utils import extend_schema
from rest_framework import status
from rest_framework.decorators import action
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from ai_agents.models import WorkflowDraft
from ai_agents.services import task_planner as planner_service
from app.utils.views import BaseModelViewSet
from rest_framework import serializers
from user.constants import UserRoleChoices


class WorkflowDraftSerializer(serializers.ModelSerializer):
    class Meta:
        model = WorkflowDraft
        fields = [
            "id",
            "status",
            "workflow_type",
            "pm_approved_at",
            "owner_committed_at",
        ]
        read_only_fields = fields

PM_APPROVE_ROLES = {
    UserRoleChoices.PROJECT_MANAGER,
    UserRoleChoices.ADMIN,
    UserRoleChoices.SUPER_ADMIN,
}

COMMIT_ROLES = {
    UserRoleChoices.OWNER,
    UserRoleChoices.SUPER_ADMIN,
}


class WorkflowDraftViewSet(BaseModelViewSet):
    queryset = WorkflowDraft.objects.filter(
        workflow_type=planner_service.WORKFLOW_TYPE,
    )
    serializer_class = WorkflowDraftSerializer
    permission_classes = [IsAuthenticated]
    http_method_names = ["get", "post", "head", "options"]

    def get_queryset(self):
        return super().get_queryset().select_related(
            "pm_approved_by",
            "owner_committed_by",
        )

    @extend_schema(
        tags=["Workflow Drafts"],
        summary="PM soft-approve a task plan (no Task rows created)",
        responses={200: dict, 400: dict, 403: dict},
    )
    @action(detail=True, methods=["post"], url_path="pm-approve")
    def pm_approve(self, request, pk=None):
        if request.user.role not in PM_APPROVE_ROLES:
            return Response(
                {"detail": "You do not have permission to approve task plans."},
                status=status.HTTP_403_FORBIDDEN,
            )
        result = planner_service.pm_approve_draft(int(pk), approved_by=request.user)
        if result.get("error"):
            return Response(result, status=status.HTTP_400_BAD_REQUEST)
        return Response(result)

    @extend_schema(
        tags=["Workflow Drafts"],
        summary="Owner commit-all — create Tasks from pm_approved draft",
        responses={200: dict, 400: dict, 403: dict},
    )
    @action(detail=True, methods=["post"], url_path="commit")
    def commit(self, request, pk=None):
        if request.user.role not in COMMIT_ROLES:
            return Response(
                {"detail": "You do not have permission to commit task plans."},
                status=status.HTTP_403_FORBIDDEN,
            )
        result = planner_service.commit_all_draft_tasks(
            int(pk),
            committed_by=request.user,
        )
        if result.get("error"):
            return Response(result, status=status.HTTP_400_BAD_REQUEST)
        return Response(result)
