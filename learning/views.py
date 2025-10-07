from django.shortcuts import render
from rest_framework import decorators

from app.utils.views import BaseModelViewSet
from learning.models import Lesson
from learning.serializers import LessonSerializer
from library.serializers import AssetSerializer


class LessonViewSet(BaseModelViewSet):
    queryset = Lesson.objects.all()
    serializer_class = LessonSerializer
    action_serializers = {"get_assets": AssetSerializer}

    @decorators.action(detail=True, methods=["get"], url_path="assets")
    def get_assets(self, request, pk=None):
        assets = self.get_object().assets.all()
        page = self.paginate_queryset(assets)
        serializer = self.get_serializer(page, many=True)
        return self.get_paginated_response(serializer.data)
