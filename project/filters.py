from app.utils.filters import BaseModelFilterSet
from project.models import Project, Task


class ProjectFilterSet(BaseModelFilterSet):
    class Meta:
        model = Project
        fields = ["status", "client"]


class TaskFilterSet(BaseModelFilterSet):
    class Meta:
        model = Task
        fields = ["status", "project", "assignee"]
