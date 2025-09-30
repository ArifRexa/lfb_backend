from django.shortcuts import render
from rest_framework.parsers import FormParser, MultiPartParser

from app.utils.mixins.views import BaseModelViewSet
from app.utils.pagination import LimitOffsetPagination, StandardLimitOffsetPagination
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


class DesignAssetViewSet(BaseModelViewSet):
    serializer_class = DesignAssetSerializer
    queryset = DesignAsset.objects.all()
    pagination_class = StandardLimitOffsetPagination
    action_serializers = {
        "list": ListAssetSerializer,
    }
    parser_classes = [MultiPartParser, FormParser]
