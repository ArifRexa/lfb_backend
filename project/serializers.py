from app.utils.mixins.serializers import BaseModelSerializer
from project.models import Project


class ProjectSerializer(BaseModelSerializer):
    class Meta:
        model = Project
        fields = "__all__"
