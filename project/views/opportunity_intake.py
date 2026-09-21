"""B12 — POST /api/v1/project/opportunities/intake/"""

from drf_spectacular.utils import extend_schema
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from project.serializers.opportunity_intake import (
    OpportunityIntakeResponseSerializer,
    OpportunityIntakeSerializer,
)
from project.services.opportunity_intake import create_opportunity_from_intake
from user.constants import UserRoleChoices

INTAKE_ALLOWED_ROLES = {
    UserRoleChoices.OWNER,
    UserRoleChoices.SUPER_ADMIN,
    UserRoleChoices.ADMIN,
    UserRoleChoices.PROJECT_MANAGER,
}


class OpportunityIntakeView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(
        tags=["Opportunity"],
        summary="Create opportunity from conversational intake (B12)",
        request=OpportunityIntakeSerializer,
        responses={201: OpportunityIntakeResponseSerializer},
    )
    def post(self, request):
        user = request.user
        if getattr(user, "role", None) not in INTAKE_ALLOWED_ROLES:
            return Response(
                {"detail": "You do not have permission to create opportunities."},
                status=status.HTTP_403_FORBIDDEN,
            )

        serializer = OpportunityIntakeSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        result = create_opportunity_from_intake(serializer.validated_data)
        if not result.get("success"):
            return Response(result, status=status.HTTP_400_BAD_REQUEST)
        return Response(result, status=status.HTTP_201_CREATED)
