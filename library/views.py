from django.shortcuts import render
from drf_spectacular.utils import extend_schema
from rest_framework import decorators
from rest_framework.parsers import FormParser, MultiPartParser

from app.utils.mixins.views import BaseModelViewSet
from app.utils.pagination import LimitOffsetPagination, StandardLimitOffsetPagination
from library.ai.meilisearch import search_documents
from library.ai.meilisearch.utils import (
    MeiliSearchPagination,
    meilisearch_assets_query_params_schema,
)
from library.models import Asset, DesignAsset
from library.serializers import (
    DesignAssetSerializer,
    ListAssetSerializer,
    AssetSerializer,
)


class AssetViewSet(BaseModelViewSet):
    serializer_class = AssetSerializer
    queryset = Asset.objects.all()
    pagination_class = StandardLimitOffsetPagination
    action_serializers = {
        "list": ListAssetSerializer,
    }
    parser_classes = [MultiPartParser, FormParser]

    @extend_schema(parameters=meilisearch_assets_query_params_schema)
    @decorators.action(
        methods=["get"],
        detail=False,
        url_path="ai-search",
        pagination_class=MeiliSearchPagination,
    )
    def ai_search(self, request):
        response = search_documents(
            query=request.query_params.get("search"),
            limit=request.query_params.get("limit"),
            offset=request.query_params.get("offset"),
            enable_ai_search=request.query_params.get("enable_ai_search"),
            filter=request.query_params,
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
