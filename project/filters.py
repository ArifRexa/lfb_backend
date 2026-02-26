from django.db.models import Count, F, Q, TextField, Value
from django.utils.timezone import now
from django_filters import filters
from rest_framework.filters import BaseFilterBackend
from django.db.models.functions import Cast, Coalesce, Greatest
from django.contrib.postgres.search import (
    SearchVector,
    SearchQuery,
    SearchRank,
    TrigramSimilarity,
)


from app.utils.filters import BaseModelFilterSet
from billing.models import BillStatusChoices
from rest_framework.filters import SearchFilter
from project.constants import (
    ProjectProposalStatusChoices,
    ProjectStatusChoices,
    TaskStatusChoices,
)
from project.models import Project, ProjectProposal, Task, TaskAsset
from project.models.catalog import DecorationMethod, MerchItem, WorkType
from project.models.project import ProjectAdditionalFee
from project.models.task import Section, TimeTracker
from user.models import UserRoleChoices


class ProjectFilterSet(BaseModelFilterSet):
    has_proposal = filters.BooleanFilter(
        field_name="proposal", lookup_expr="isnull", exclude=True
    )
    proposal_status = filters.ChoiceFilter(
        choices=ProjectProposalStatusChoices.choices,
        null_value=None,
        method="filter_proposal_status",
    )
    approaching_billing = filters.BooleanFilter(method="filter_approaching_billing")
    status = filters.ChoiceFilter(
        method="filter_by_status", choices=ProjectStatusChoices.choices
    )

    def filter_proposal_status(self, queryset, name, value):
        return queryset.filter(proposal__status=value)

    def filter_approaching_billing(self, queryset, name, value):
        """
        Filter projects that have 2/3 or more of their tasks completed.
        This indicates projects approaching billing stage.
        """
        # Annotate with task counts (only main tasks)
        queryset = queryset.annotate(
            total_tasks=Count(
                "tasks",
                filter=Q(
                    tasks__parent__isnull=True, tasks__parent_version__isnull=True
                ),
                distinct=True,
            ),
            completed_tasks=Count(
                "tasks",
                filter=Q(
                    tasks__completed_at__isnull=False,
                    tasks__parent__isnull=True,
                    tasks__parent_version__isnull=True,
                ),
                distinct=True,
            ),
        )

        if value:
            # >= 2/3 completed: completed_tasks * 3 >= total_tasks * 2
            return queryset.filter(
                Q(
                    status__in=[
                        ProjectStatusChoices.BILLABLE,
                        ProjectStatusChoices.BILLED,
                        ProjectStatusChoices.PAID,
                    ]
                )
                | Q(billable_at__isnull=False)
                | Q(billed_at__isnull=True)
                | Q(paid_at__isnull=True)
                | Q(
                    latest_invoice__status__in=[
                        BillStatusChoices.DRAFT,
                        BillStatusChoices.SENT,
                        BillStatusChoices.APPROVED,
                        BillStatusChoices.CANCELLED,
                        BillStatusChoices.OVERDUE,
                        BillStatusChoices.PAID,
                    ]
                )
            ).filter(
                total_tasks__gt=0,
                completed_tasks__gte=F("total_tasks") * (2 / 3),
            )
        elif value is False:
            # < 2/3 completed
            return queryset.filter(
                Q(total_tasks=0) | Q(completed_tasks__lt=F("total_tasks") * (2 / 3))
            )
        return value

    def filter_by_status(self, queryset, name, value):
        if value:
            if value in [
                ProjectStatusChoices.BILLABLE,
                ProjectStatusChoices.BILLED,
                ProjectStatusChoices.PAID,
            ]:
                if value == ProjectStatusChoices.BILLABLE:
                    return queryset.exclude(
                        Q(latest_invoice__status=BillStatusChoices.APPROVED)
                        | Q(latest_invoice__status=BillStatusChoices.PAID)
                    ).filter(Q(status=ProjectStatusChoices.BILLABLE))
                elif value == ProjectStatusChoices.BILLED:
                    return queryset.filter(
                        Q(latest_invoice__status=BillStatusChoices.APPROVED)
                    )
                elif value == ProjectStatusChoices.PAID:
                    return queryset.filter(
                        Q(latest_invoice__status=BillStatusChoices.PAID)
                    )
            status_list = [status.strip() for status in value.split(",")]
            return queryset.filter(status__in=status_list)
        return queryset

    class Meta:
        model = Project
        fields = ["status", "client", "approaching_billing"]


class TaskFilterSet(BaseModelFilterSet):
    action_required = filters.BooleanFilter(method="filter_action_required")
    dependency_eligible = filters.NumberFilter(
        method="filter_eligible_for_dependency",
    )
    status = filters.BaseCSVFilter(field_name="status", lookup_expr="in")
    client = filters.NumberFilter(field_name="project__client")
    due_at = filters.DateFilter(field_name="due_at", lookup_expr="date")
    due_at_week = filters.NumberFilter(field_name="due_at", lookup_expr="week")
    due_at_month = filters.NumberFilter(field_name="due_at", lookup_expr="month")
    due_at_year = filters.NumberFilter(field_name="due_at", lookup_expr="year")

    has_parent = filters.BooleanFilter(
        method="filter_has_parent",
    )
    has_parent_version = filters.BooleanFilter(
        method="filter_has_parent_version",
    )
    has_due_at = filters.BooleanFilter(method="filter_has_due_at")

    exclude_billed_items = filters.BooleanFilter(method="filter_exclude_billed_items")

    vertical = filters.ChoiceFilter(
        choices=(
            ("unassigned", "Unassigned"),
            ("design", "Design"),
            ("production", "Production"),
            ("photography", "Photography"),
            ("warehouse", "Warehouse"),
            ("other", "Other"),
        ),
        method="filter_by_vertical",
    )
    exclude_outdated = filters.BooleanFilter(
        method="filter_exclude_outdated",
    )

    def filter_has_due_at(self, queryset, name, value):
        if value:
            return queryset.exclude(due_at__isnull=True)
        return queryset

    def filter_exclude_billed_items(self, queryset, name, value):
        if value:
            # return the items that were not billed
            return queryset.filter(billed_at__isnull=True)
        return queryset

    def filter_exclude_outdated(self, queryset, name, value):
        if value:
            today = now().date()
            return queryset.exclude(due_at__date__lt=today)
        return queryset

    def filter_by_vertical(self, queryset, name, value):
        vertical_roles = {
            "design": [UserRoleChoices.DESIGN_LEAD, UserRoleChoices.JR_DESIGNER],
            "production": [
                UserRoleChoices.PHOTOGRAPHER_LEAD,
                UserRoleChoices.JR_PRODUCTION,
            ],
            "photography": [
                UserRoleChoices.PHOTOGRAPHER_LEAD,
                UserRoleChoices.JR_PHOTOGRAPHER,
            ],
            "warehouse": [UserRoleChoices.WAREHOUSE],
        }
        if value:
            queryset = queryset.filter(completed_at__isnull=True)
            if value == "unassigned":
                return queryset.filter(assignee__isnull=True)
            elif value == "other":
                return queryset.filter(
                    assignee__isnull=False,
                ).exclude(
                    assignee__role__in=[
                        UserRoleChoices.DESIGN_LEAD,
                        UserRoleChoices.JR_DESIGNER,
                        UserRoleChoices.PHOTOGRAPHER_LEAD,
                        UserRoleChoices.JR_PRODUCTION,
                        UserRoleChoices.PHOTOGRAPHER_LEAD,
                        UserRoleChoices.JR_PHOTOGRAPHER,
                        UserRoleChoices.WAREHOUSE,
                    ],
                )
            elif value in vertical_roles:
                return queryset.filter(assignee__role__in=vertical_roles.get(value))
        return queryset

    def filter_has_parent(self, queryset, name, value):
        "if true: hide the subtasks else show all. this is basically `hide subtasks`"
        if value:
            return queryset.filter(parent__isnull=True)
        return queryset

    def filter_has_parent_version(self, queryset, name, value):
        "if true: hide the revisions else show all. this is basically `hide revisions`"
        if value:
            return queryset.filter(parent_version__isnull=True)
        return queryset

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

    class Meta:
        model = Task
        fields = [
            "status",
            "project",
            "assignee",
            "action_required",
            "client",
            "assigned_by",
            "section",
        ]


class TaskSearchFilter(SearchFilter):
    search_param = "search"
    search_config = "simple"
    search_type = "websearch"
    min_rank = 0.08
    min_similarity = 0.15

    def filter_queryset(self, request, queryset, view):
        query = request.query_params.get(self.search_param, "").strip()
        if not query:
            return queryset

        search_fields = [
            "id",
            "name",
            "description_text",
            "purchase_order__vendor__name",
            "purchase_order__code",
        ]
        trigram_fields = [
            "id",
            "name",
            "purchase_order__vendor__name",
            "purchase_order__code",
        ]

        searchable_fields = list(dict.fromkeys([*search_fields, *trigram_fields]))
        alias_map = {
            field: f"_search_text_{field.replace('__', '_')}"
            for field in searchable_fields
        }

        text_annotations = {
            alias: Coalesce(
                Cast(field, output_field=TextField()),
                Value(""),
                output_field=TextField(),
            )
            for field, alias in alias_map.items()
        }
        queryset = queryset.annotate(**text_annotations)

        weight_map = {0: "A", 1: "B", 2: "C", 3: "D"}
        vector = None
        for i, field in enumerate(search_fields):
            weight = weight_map.get(i, "D")
            sv = SearchVector(
                alias_map[field], weight=weight, config=self.search_config
            )
            vector = sv if vector is None else vector + sv

        fts_query = SearchQuery(
            query,
            search_type=self.search_type,
            config=self.search_config,
        )

        annotations = {
            "_search_rank": SearchRank(vector, fts_query),
        }

        filters = Q(_search_rank__gte=self.min_rank)
        if trigram_fields:
            sim = (
                Greatest(
                    *[TrigramSimilarity(alias_map[f], query) for f in trigram_fields]
                )
                if len(trigram_fields) > 1
                else TrigramSimilarity(alias_map[trigram_fields[0]], query)
            )
            annotations["_search_sim"] = sim
            filters |= Q(_search_sim__gte=self.min_similarity)
            order_fields = ["-_search_rank", "-_search_sim"]
        else:
            order_fields = ["-_search_rank"]

        return queryset.annotate(**annotations).filter(filters).order_by(*order_fields)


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


class SectionFilterSet(BaseModelFilterSet):
    class Meta:
        model = Section
        fields = ["project"]


class AdditionalFeeFilterSet(BaseModelFilterSet):
    class Meta:
        model = ProjectAdditionalFee
        fields = ["project"]


class TimeTrackerFilterSet(BaseModelFilterSet):
    class Meta:
        model = TimeTracker
        fields = ["user", "task", "date", "is_active"]
