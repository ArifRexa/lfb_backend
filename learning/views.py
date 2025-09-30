from django.shortcuts import render

from app.utils.mixins.views import BaseModelViewSet
from learning.models import Lesson
from learning.serializers import LessonSerializer


class LessonViewSet(BaseModelViewSet):
    queryset = Lesson.objects.all()
    serializer_class = LessonSerializer
