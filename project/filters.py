from django.db.models import Q, DurationField, ExpressionWrapper, F, DurationField, Case, When, Value, IntegerField
from django_filters import filters
from app.utils.filters import BaseModelFilterSet
from project.constants import ProjectProposalStatusChoices, TaskStatusChoices
from project.models import Project, ProjectProposal, Task, TaskAsset
from project.models.catalog import (
    DecorationMethod,
    MerchItem,
    WorkType,
)
from user.models import UserRoleChoices
from django.db.models import ExpressionWrapper, F
from django.db.models.functions import Now


class ProjectFilterSet(BaseModelFilterSet):
    class Meta:
        model = Project
        fields = ["status", "client"]


class TaskFilterSet(BaseModelFilterSet):
    action_required = filters.BooleanFilter(method="filter_action_required")
    dependency_eligible = filters.NumberFilter(
        method="filter_eligible_for_dependency",
    )
    status = filters.BaseCSVFilter(field_name="status", lookup_expr="in")
    client = filters.NumberFilter(field_name="project__client")
    sort_by_soonest_due = filters.BooleanFilter(method="filter_sort_by_soonest_due")

    def filter_eligible_for_dependency(self, queryset, name, value):
        """
        returns the tasks where the parent can not be referenced for a given id
        """
        if value:
            return queryset.exclude(
                Q(id=value) | Q(parent_id=value) | Q(parent__parent_id=value)
            )

    def filter_action_required(self, queryset, name, value):
        """
        Filter tasks based on the user's role and action required status.

        - For CLIENT role: Tasks that are in the REVIEW status and belong to their projects.

        """
        if value:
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
    
    # def filter_sort_by_soonest_due(self, queryset, name, value):
    #     """
    #     Sort tasks by how long they have been pending (oldest first)
    #     """
    #     if value:
    #         return (
    #             queryset
    #             .filter(due_at__isnull=False)
    #             .annotate(
    #                 pending_duration=ExpressionWrapper(
    #                     F("due_at") - Now(),
    #                     output_field=DurationField()
    #                 )
    #             )
    #             .order_by("pending_duration")  # longest pending first
    #         )

    #     return queryset

    def filter_sort_by_soonest_due(self, queryset, name, value):
        """
        Order tasks as:
        1. Upcoming due dates (soonest first)
        2. due_at = NULL
        3. Past / overdue tasks
        """
        if not value:
            return queryset

        return (
            queryset
            .annotate(
                time_from_now=ExpressionWrapper(
                    F("due_at") - Now(),
                    output_field=DurationField()
                ),

                due_bucket=Case(
                    # Future & today
                    When(due_at__gte=Now(), then=Value(1)),

                    # Null due date
                    When(due_at__isnull=True, then=Value(2)),

                    # Past / overdue
                    When(due_at__lt=Now(), then=Value(3)),

                    output_field=IntegerField()
                )
            )
            .order_by(
                "due_bucket",
                "time_from_now"
            )
        )


    class Meta:
        model = Task
        fields = ["status", "project", "assignee", "action_required", "client"]


class TaskAssetFilterSet(BaseModelFilterSet):
    class Meta:
        model = TaskAsset
        fields = ["task", "entry_type"]


class ProjectProposalFilterSet(BaseModelFilterSet):
    is_action_required = filters.BooleanFilter(method="filter_is_action_required")

    class Meta:
        model = ProjectProposal
        fields = ["project"]

    def filter_is_action_required(self, queryset, name, value):
        """
        Filter project proposals based on whether action is required from the user.

        - For CLIENT role: Proposals that are in the PENDING or REVIEW status for their projects.

        """
        user = self.request.user
        role = getattr(user, "role", None)

        role_based_filters = {
            UserRoleChoices.CLIENT: Q(
                project__client=user,
                status__in=[
                    ProjectProposalStatusChoices.PENDING,
                ],
            ),
            UserRoleChoices.OWNER: Q(
                status=ProjectProposalStatusChoices.REVIEW,
            ),
        }

        return queryset.filter(role_based_filters.get(role, Q()))


class MerchItemFilterSet(BaseModelFilterSet):
    class Meta:
        model = MerchItem
        fields = [
            "work_type",
        ]


class DecorationMethodFilterSet(BaseModelFilterSet):
    class Meta:
        model = DecorationMethod
        fields = []


class WorkTypeFilterSet(BaseModelFilterSet):
    class Meta:
        model = WorkType
        fields = ["category"]
