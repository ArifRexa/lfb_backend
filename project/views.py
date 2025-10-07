from django.shortcuts import render

from app.utils.views import AudienceFilterFn, BaseModelViewSet
from project.models import Project
from project.serializers import ProjectSerializer
from user.constants import UserRoleChoices


# Create your views here.
class ProjectViewSet(BaseModelViewSet):
    queryset = Project.objects.all()
    serializer_class = ProjectSerializer

    audience_lookups: dict[UserRoleChoices, AudienceFilterFn | str] = {
        UserRoleChoices.CLIENT: "client",
    }
