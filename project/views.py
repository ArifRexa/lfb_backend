from django.shortcuts import render

from app.utils.views import BaseModelViewSet
from project.models import Project
from project.serializers import ProjectSerializer


# Create your views here.
class ProjectViewSet(BaseModelViewSet):
    queryset = Project.objects.all()
    serializer_class = ProjectSerializer
