from django.shortcuts import render
from drf_spectacular.utils import extend_schema
from rest_framework import decorators
from rest_framework.parsers import FormParser, MultiPartParser

from app.utils.views import BaseModelViewSet
from app.utils.pagination import LimitOffsetPagination, StandardLimitOffsetPagination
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


class DesignAssetViewSet(BaseModelViewSet):
    serializer_class = DesignAssetSerializer
    queryset = DesignAsset.objects.all()
    pagination_class = StandardLimitOffsetPagination
    action_serializers = {
        "list": ListAssetSerializer,
    }
    parser_classes = [MultiPartParser, FormParser]
