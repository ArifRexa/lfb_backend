from django.shortcuts import render

from app.utils.views import BaseModelViewSet
from client.filters import BrandKitFilterSet
from client.models import BrandKit
from client.serializers import BrandKitSerializer


class BrandKitViewSet(BaseModelViewSet):
    serializer_class = BrandKitSerializer
    queryset = BrandKit.objects.all()
    filterset_class = BrandKitFilterSet
