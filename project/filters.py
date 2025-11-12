from django.db.models import Q
from django_filters import filters
from app.utils.filters import BaseModelFilterSet
from project.constants import TaskStatusChoices
from project.models import Project, ProjectProposal, Task, TaskAsset
from project.models.catalog import (
    DecorationMethod,
    DeliveryMethod,
    MerchItem,
)
from user.models import UserRoleChoices


class ProjectFilterSet(BaseModelFilterSet):
    class Meta:
        model = Project
        fields = ["status", "client"]


class TaskFilterSet(BaseModelFilterSet):
    action_required = filters.BooleanFilter(method="filter_action_required")

    def filter_action_required(self, queryset, name, value):
        """
        Filter tasks based on the user's role and action required status.

        - For CLIENT role: Tasks that are in the REVIEW status and belong to their projects.

        """
        user = self.request.user
        role = getattr(user, "role", None)

        role_based_filters = {
            UserRoleChoices.CLIENT: Q(
                parent__isnull=True,
                status=TaskStatusChoices.REVIEW,
                project__client=user,
            ),
            # TODO: FILTER FOR OTHER ROLES
        }

        return queryset.filter(role_based_filters.get(role, Q()))

    class Meta:
        model = Task
        fields = ["status", "project", "assignee", "action_required"]


class TaskAssetFilterSet(BaseModelFilterSet):
    class Meta:
        model = TaskAsset
        fields = ["task", "entry_type"]


class ProjectProposalFilterSet(BaseModelFilterSet):
    class Meta:
        model = ProjectProposal
        fields = ["project"]


class MerchItemFilterSet(BaseModelFilterSet):
    class Meta:
        model = MerchItem
        fields = ["category", "default_work_type"]


class DecorationMethodFilterSet(BaseModelFilterSet):
    class Meta:
        model = DecorationMethod
        fields = []


class DeliveryMethodFilterSet(BaseModelFilterSet):
    class Meta:
        model = DeliveryMethod
        fields = ["is_default"]
