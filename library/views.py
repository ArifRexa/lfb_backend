from django.shortcuts import render
from rest_framework.parsers import FormParser, MultiPartParser

from app.utils.mixins.views import BaseModelViewSet
from app.utils.pagination import LimitOffsetPagination, StandardLimitOffsetPagination
from library.models import DesignAsset
from library.serializers import DesignAssetListSerializer, DesignAssetSerializer


class DesignAssetViewSet(BaseModelViewSet):
    serializer_class = DesignAssetSerializer
    queryset = DesignAsset.objects.all()
    pagination_class = StandardLimitOffsetPagination
    action_serializers = {
        "list": DesignAssetListSerializer,
    }
    parser_classes = [MultiPartParser, FormParser]
