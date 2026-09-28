from __future__ import annotations

from django_filters.rest_framework import DjangoFilterBackend
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, OpenApiResponse, extend_schema
from rest_framework import status
from rest_framework.decorators import action
from rest_framework.response import Response

from app.utils.views import BaseModelViewSet
from project.filters import WorkloadFilterSet
from project.serializers.workload import (
    SwimlaneQuerySerializer,
    WorkloadAnalyzeRequestSerializer,
    WorkloadAnalyzeResponseSerializer,
)
from project.serializers.workload_apply import WorkloadApplyRecommendationSerializer
from project.serializers.workload_reassign import WorkloadReassignSerializer
from project.services.workload_sensitivity_apply import apply_sensitivity_recommendation
from project.services.workload import build_team_swimlane
from project.services.workload_reassign import apply_workload_reassignments
from project.services.workload_sensitivity import analyze_workload_sensitivity
from user.constants import UserRoleChoices
from user.models import User
from user.serializers import UserBasicInfoSerializer

SWIMLANE_ALLOWED_ROLES = {
    UserRoleChoices.OWNER,
    UserRoleChoices.SUPER_ADMIN,
    UserRoleChoices.ADMIN,
    UserRoleChoices.PROJECT_MANAGER,
}

CLIENT_ROLES = [
    UserRoleChoices.CLIENT,
    UserRoleChoices.COMPANY_ADMIN,
    UserRoleChoices.COMPANY_MANAGER,
]


class WorkloadViewSet(BaseModelViewSet):
    
    queryset = User.objects.none()
    serializer_class = UserBasicInfoSerializer
    http_method_names = ["get", "post", "post"]
    filterset_class = WorkloadFilterSet
    filter_backends = [DjangoFilterBackend]

    def get_swimlane_users_queryset(self):
        return (
            User.objects.exclude(role__in=CLIENT_ROLES)
            .filter(is_active=True)
            .order_by("name")
        )

    @extend_schema(
        tags=["Workload"],
        summary="Team Swimlane — capacity & utilisation",
        description=(
            "Returns per-member capacity, utilisation, and scheduled/unscheduled "
            "tasks for the requested date range.\n\n"
            "**Dates:** `start_date` / `end_date` optional — omit both to use "
            "the current ISO week (Mon–Sun).\n\n"
            "**Utilisation formula:** `sum(estimated_hours) ÷ effective_period_capacity`\n\n"
            "**Status bands:**\n"
            "- `under` — < 60 %\n"
            "- `optimal` — 60–85 %\n"
            "- `heavy` — 85–100 %\n"
            "- `overloaded` — > 100 %\n\n"
            "**Subtask rollup:** parent bars include a `subtasks` array and "
            "`total_estimated_hours` (sum of children).\n\n"
            "**Synthetic start:** tasks with only `due_at` get a visual start "
            "derived from `due_at − ceil(estimated_hours / 6)` workdays.\n\n"
            "**Pipeline (`include_pipeline=true`):** QUALIFIED / "
            "PROPOSAL_REQUESTED Opportunities with `estimated_project_hours` "
            "are attached as `pipeline_tasks` per stakeholder (hours split "
            "evenly). Active utilisation is unchanged; what-if fields "
            "`pipeline_hours`, `utilization_with_pipeline_pct`, and "
            "`status_with_pipeline` are added. Unassigned pipeline items "
            "appear under `summary.unassigned_pipeline`.\n\n"
            "**Access:** Owner, Project Manager, Admin, Super Admin."
        ),
        parameters=[
            SwimlaneQuerySerializer,
            OpenApiParameter(
                name="role",
                type=OpenApiTypes.STR,
                location=OpenApiParameter.QUERY,
                required=False,
                description=(
                    "Filter to a single user role "
                    "(e.g. `manager_project`). Handled by WorkloadFilterSet."
                ),
            ),
            OpenApiParameter(
                name="user_ids",
                type=OpenApiTypes.STR,
                location=OpenApiParameter.QUERY,
                required=False,
                description=(
                    "Comma-separated user IDs to include (e.g. `1,4,7`). "
                    "Handled by WorkloadFilterSet."
                ),
            ),
        ],
        responses={
            200: OpenApiResponse(description="Swimlane payload"),
            400: OpenApiResponse(description="Missing or invalid query parameters"),
            403: OpenApiResponse(description="Insufficient role"),
        },
    )
    @action(detail=False, methods=["get"], url_path="team-swimlane")
    def team_swimlane(self, request):
        if request.user.role not in SWIMLANE_ALLOWED_ROLES:
            return Response(
                {"detail": "You do not have permission to view team workload."},
                status=status.HTTP_403_FORBIDDEN,
            )

        query = SwimlaneQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        params = query.validated_data

        users = list(self.filter_queryset(self.get_swimlane_users_queryset()))

        return Response(
            build_team_swimlane(
                users=users,
                period_start=params["start_date"],
                period_end=params["end_date"],
                sort_by=params["sort_by"],
                group_by=params["group_by"],
                include_pipeline=params.get("include_pipeline", False),
                include_tentative=params.get("include_tentative", True),
            )
        )

    @extend_schema(
        tags=["Workload"],
        summary="Reassign active or tentative workload (batch supported)",
        request=WorkloadReassignSerializer,
        responses={200: OpenApiResponse(description="Reassign result with warnings")},
    )
    @action(detail=False, methods=["post"], url_path="reassign")
    def reassign(self, request):
        if request.user.role not in SWIMLANE_ALLOWED_ROLES:
            return Response(
                {"detail": "You do not have permission to reassign workload."},
                status=status.HTTP_403_FORBIDDEN,
            )

        query = SwimlaneQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        period = query.validated_data

        body = WorkloadReassignSerializer(data=request.data)
        body.is_valid(raise_exception=True)

        result = apply_workload_reassignments(
            body.get_reassignments_list(),
            period_start=period["start_date"],
            period_end=period["end_date"],
            acting_user=request.user,
        )
        if result.get("error") and not result.get("applied"):
            return Response(result, status=status.HTTP_400_BAD_REQUEST)
        code = status.HTTP_200_OK if result.get("success") else status.HTTP_400_BAD_REQUEST
        return Response(result, status=code)

    @extend_schema(
        tags=["Workload"],
        summary="Workload sensitivity analysis (B20)",
        description=(
            "Read-only reassign recommendations: members over target utilization, "
            "moveable tasks, and ranked move impacts. Does not mutate tasks."
        ),
        request=WorkloadAnalyzeRequestSerializer,
        responses={
            200: OpenApiResponse(description="Sensitivity analyze payload"),
            400: OpenApiResponse(description="Invalid request body"),
            403: OpenApiResponse(description="Insufficient role"),
        },
    )
    @action(detail=False, methods=["post"], url_path="analyze")
    def analyze(self, request):
        if request.user.role not in SWIMLANE_ALLOWED_ROLES:
            return Response(
                {"detail": "You do not have permission to analyze team workload."},
                status=status.HTTP_403_FORBIDDEN,
            )

        body = WorkloadAnalyzeRequestSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        params = body.validated_data

        users = list(self.filter_queryset(self.get_swimlane_users_queryset()))

        payload = analyze_workload_sensitivity(
            users=users,
            period_start=params["start_date"],
            period_end=params["end_date"],
            target_utilization_pct=params["target_utilization_pct"],
            include_pipeline=params.get("include_pipeline", False),
            include_tentative=params.get("include_tentative", True),
        )
        return Response(
            WorkloadAnalyzeResponseSerializer(
                payload,
                context={"users_by_id": {u.pk: u for u in users}},
            ).data
        )

    @extend_schema(
        tags=["Workload"],
        summary="Apply a single sensitivity recommendation (A14)",
        request=WorkloadApplyRecommendationSerializer,
        responses={200: OpenApiResponse(description="Apply result")},
    )
    @action(detail=False, methods=["post"], url_path="apply-recommendation")
    def apply_recommendation(self, request):
        if request.user.role not in SWIMLANE_ALLOWED_ROLES:
            return Response(
                {"detail": "You do not have permission to apply workload recommendations."},
                status=status.HTTP_403_FORBIDDEN,
            )
        query = SwimlaneQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        period = query.validated_data

        body = WorkloadApplyRecommendationSerializer(data=request.data)
        body.is_valid(raise_exception=True)

        result = apply_sensitivity_recommendation(
            body.validated_data,
            period_start=period["start_date"],
            period_end=period["end_date"],
            acting_user=request.user,
        )
        if not result.get("success"):
            return Response(result, status=status.HTTP_400_BAD_REQUEST)
        return Response(result)
