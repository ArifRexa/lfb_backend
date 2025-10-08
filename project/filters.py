from app.utils.filters import BaseModelFilterSet
from project.models import Project


class ProjectFilterSet(BaseModelFilterSet):
    class Meta:
        model = Project
        fields = ["status", "client"]
