from __future__ import annotations

from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework import status
from rest_framework.decorators import action
from rest_framework.exceptions import MethodNotAllowed, PermissionDenied
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.response import Response

from app.utils.views import BaseModelViewSet
from client.models import AdditionalStoreInfo
from client.serializers import (
    AdditionalStoreInfoSerializer,
    SalesReportUploadSerializer,
)
from user.constants import UserRoleChoices


class SalesReportViewSet(BaseModelViewSet):
    queryset = AdditionalStoreInfo.objects.none()
    serializer_class = SalesReportUploadSerializer
    http_method_names = ["post", "head", "options"]
    parser_classes = [MultiPartParser, FormParser]

    def create(self, request, *args, **kwargs):
        raise MethodNotAllowed(request.method)

    @extend_schema(
        summary="Upload and extract a sales report",
        description=(
            "Save an Excel or CSV sales report locally and return its latest day data "
            "grouped by week, store, and item, matching the notebook output. "
            "Any authenticated user may upload the report. "
            "Store names are matched case-insensitively to each client user's "
            "additional_info.toast_store_identifier, "
            "then each mapped client's AdditionalStoreInfo is updated under the "
            "normalized week key."
        ),
        request=SalesReportUploadSerializer,
        responses={
            200: OpenApiResponse(description="Sales report extracted successfully."),
            400: OpenApiResponse(description="Invalid file or workbook structure."),
        },
        tags=["Client - Sales Reports"],
    )
    @action(detail=False, methods=["post"], url_path="extract")
    def extract(self, request):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        result = serializer.save()
        return Response(result, status=status.HTTP_200_OK)


class ClientAdditionalStoreInfoViewSet(BaseModelViewSet):
    queryset = AdditionalStoreInfo.objects.select_related("client")
    serializer_class = AdditionalStoreInfoSerializer
    lookup_field = "client_id"
    lookup_url_kwarg = "client_id"
    lookup_value_regex = r"\d+"
    http_method_names = ["get", "head", "options"]

    def list(self, request, *args, **kwargs):
        raise MethodNotAllowed(request.method)

    @extend_schema(
        summary="Get a client's additional store information",
        description=(
            "Return AdditionalStoreInfo for the supplied client user ID. "
            "Client users may only request their own record."
        ),
        responses={
            200: AdditionalStoreInfoSerializer,
            403: OpenApiResponse(description="A client requested another client."),
            404: OpenApiResponse(description="Additional store information not found."),
        },
        tags=["Client - Sales Reports"],
    )
    def retrieve(self, request, *args, **kwargs):
        client_id = int(kwargs["client_id"])
        if request.user.role == UserRoleChoices.CLIENT and request.user.id != client_id:
            raise PermissionDenied(
                "Client users can only access their own additional store information."
            )

        return super().retrieve(request, *args, **kwargs)
