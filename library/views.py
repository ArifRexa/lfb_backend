import os
from urllib.parse import quote, urlparse

from b2sdk.v2 import B2Api
from drf_spectacular.utils import extend_schema
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter
from rest_framework import decorators
from rest_framework.exceptions import ValidationError
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.response import Response

from app.utils.views import BaseModelViewSet
from app.utils.pagination import StandardLimitOffsetPagination
from library.ai.meilisearch import search_documents, get_similar_documents
from library.ai.meilisearch.utils import (
    MeiliSearchPagination,
    meilisearch_assets_query_params_schema,
)
from library.filters import AssetFilterSet
from library.models import Asset, DesignAsset
from library.serializers import (
    DesignAssetSerializer,
    ListAssetSerializer,
    AssetSerializer,
)
from user.constants import UserRoleChoices


class AssetViewSet(BaseModelViewSet):
    serializer_class = AssetSerializer
    queryset = Asset.objects.all()
    pagination_class = StandardLimitOffsetPagination
    action_serializers = {
        "list": ListAssetSerializer,
    }
    parser_classes = [MultiPartParser, FormParser]
    filterset_class = AssetFilterSet

    @extend_schema(parameters=meilisearch_assets_query_params_schema)
    @decorators.action(
        methods=["get"],
        detail=False,
        url_path="ai-search",
        pagination_class=MeiliSearchPagination,
    )
    def ai_search(self, request):
        # Build filter dict from query params
        filter_params = dict(request.query_params)

        # Auto-inject created_by_id filter for CLIENT role users
        if request.user.role == UserRoleChoices.CLIENT:
            filter_params["created_by_id"] = request.user.id

        if request.query_params.get("show_similar"):
            similar_for_id = request.query_params.get("similar_for_id")
            response = get_similar_documents(
                document_id=similar_for_id,
                limit=request.query_params.get("limit"),
                offset=request.query_params.get("offset"),
                filter=filter_params,
            )
        else:
            response = search_documents(
                query=request.query_params.get("search"),
                limit=request.query_params.get("limit"),
                offset=request.query_params.get("offset"),
                enable_ai_search=request.query_params.get("enable_ai_search"),
                filter=filter_params,
            )
        page = self.paginate_queryset(response)
        return self.get_paginated_response(page)

    @extend_schema(
        parameters=[
            OpenApiParameter(
                name="url",
                description="Existing S3-compatible file URL or storage reference.",
                required=True,
                type=OpenApiTypes.STR,
                location=OpenApiParameter.QUERY,
            ),
        ]
    )
    @decorators.action(methods=["get"], detail=False, url_path="download-url")
    def get_download_url(self, request):
        raw_url = (request.query_params.get("url") or "").strip()
        if not raw_url:
            raise ValidationError("'url' query param is required")

        bucket_name = os.getenv("AWS_STORAGE_BUCKET_NAME", "").strip()
        key_id = os.getenv("AWS_ACCESS_KEY_ID", "").strip()
        app_key = os.getenv("AWS_SECRET_ACCESS_KEY", "").strip()
        if not bucket_name or not key_id or not app_key:
            raise ValidationError(
                "Missing env vars: AWS_STORAGE_BUCKET_NAME, AWS_ACCESS_KEY_ID, AWS_SECRET_ACCESS_KEY"
            )

        parsed = urlparse(raw_url)
        file_name = (parsed.path if parsed.scheme else raw_url).lstrip("/")
        if file_name.startswith(f"{bucket_name}/"):
            file_name = file_name[len(bucket_name) + 1 :]
        if not file_name:
            raise ValidationError("Invalid B2 file url")

        b2_api = B2Api()
        try:
            b2_api.authorize_account(
                realm="production",
                application_key_id=key_id,
                application_key=app_key,
            )
            bucket = b2_api.get_bucket_by_name(bucket_name)
            download_url = bucket.get_download_url(file_name)
            auth_token = bucket.get_download_authorization(
                file_name_prefix=file_name,
                valid_duration_in_seconds=3600,
            )
        except Exception as exc:
            raise ValidationError(f"Could not generate B2 download link: {exc}")

        separator = "&" if "?" in download_url else "?"
        signed_url = (
            f"{download_url}{separator}Authorization={quote(auth_token, safe='')}"
        )
        return Response({"url": signed_url})


class DesignAssetViewSet(BaseModelViewSet):
    serializer_class = DesignAssetSerializer
    queryset = DesignAsset.objects.all()
    pagination_class = StandardLimitOffsetPagination
    action_serializers = {
        "list": ListAssetSerializer,
    }
    parser_classes = [MultiPartParser, FormParser]
