from datetime import timedelta

from django.contrib.postgres.search import (
    SearchQuery,
    SearchRank,
    SearchVector,
    TrigramSimilarity,
    TrigramWordSimilarity,
)
from django.db.models import Count, F, Q, TextField, Value
from django.db.models.functions import Cast, Coalesce, Greatest
from django.utils.timezone import localdate, now
from django_filters import filters
from rest_framework.filters import BaseFilterBackend, SearchFilter

from app.utils.filters import BaseModelFilterSet, FloatRangeFilter
from billing.models import BillStatusChoices
from project.constants import (
    ProjectProposalStatusChoices,
    ProjectStatusChoices,
    TaskStatusChoices,
)
from project.models import Project, ProjectProposal, Task, TaskAsset
from project.models.catalog import DecorationMethod, MerchItem, WorkType
from project.models.project import ProjectAdditionalFee, ProjectStage, ProjectStageTemplate
from project.models.task import Section, TimeTracker
from project.task_vertical import VERTICAL_FILTER_CHOICES
from user.models import User, UserRoleChoices


class ProjectFilterSet(BaseModelFilterSet):
    exclude_pending = filters.BooleanFilter(method="filter_exclude_pending")
    has_proposal = filters.BooleanFilter(
        field_name="proposal", lookup_expr="isnull", exclude=True
    )
    proposal_status = filters.ChoiceFilter(
        choices=ProjectProposalStatusChoices.choices,
        null_value=None,
        method="filter_proposal_status",
    )
    # approaching_billing = filters.BooleanFilter(method="filter_approaching_billing")
    status = filters.ChoiceFilter(
        method="filter_by_status", choices=ProjectStatusChoices.choices
    )
    client = filters.BaseCSVFilter(field_name="client", lookup_expr="in")
    company = filters.NumberFilter(field_name="client__company_id")

    def filter_proposal_status(self, queryset, name, value):
        return queryset.filter(proposal__status=value)

    def filter_exclude_pending(self, queryset, name, value):
        if value is True:
            return queryset.exclude(status=ProjectStatusChoices.PENDING)
        if value is False:
            return queryset.filter(status=ProjectStatusChoices.PENDING)
        return queryset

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
            status_list = [status.strip() for status in value.split(",")]
            return queryset.filter(status__in=status_list)
        return queryset

    class Meta:
        model = Project
        fields = [
            "status",
            "client",
            "company",
            "exclude_pending",
            # "approaching_billing",
        ]


class TaskFilterSet(BaseModelFilterSet):
    """
    complete filter with associated foreign fields
    """

    action_required = filters.BooleanFilter(method="filter_action_required")
    dependency_eligible = filters.NumberFilter(
        method="filter_eligible_for_dependency",
    )
    status = filters.BaseCSVFilter(field_name="status", lookup_expr="in")
    client = filters.BaseCSVFilter(field_name="project__client", lookup_expr="in")
    company = filters.NumberFilter(field_name="project__client__company")
    due_at = filters.DateFilter(field_name="due_at", lookup_expr="date")
    due_at_after = filters.DateFilter(field_name="due_at", lookup_expr="date__gte")
    due_at_before = filters.DateFilter(field_name="due_at", lookup_expr="date__lte")
    due_at_week = filters.NumberFilter(field_name="due_at", lookup_expr="week")
    due_at_month = filters.NumberFilter(field_name="due_at", lookup_expr="month")
    due_at_year = filters.NumberFilter(field_name="due_at", lookup_expr="year")
    due_period = filters.ChoiceFilter(
        choices=(
            ("this_week", "This week"),
            ("upcoming", "Upcoming"),
        ),
        method="filter_due_period",
    )

    has_parent = filters.BooleanFilter(
        method="filter_has_parent",
    )
    has_parent_version = filters.BooleanFilter(
        method="filter_has_parent_version",
    )
    has_due_at = filters.BooleanFilter(method="filter_has_due_at")

    exclude_billed_items = filters.BooleanFilter(method="filter_exclude_billed_items")

    vertical = filters.MultipleChoiceFilter(
        choices=VERTICAL_FILTER_CHOICES,
        method="filter_by_vertical",
    )
    exclude_outdated = filters.BooleanFilter(
        method="filter_exclude_outdated",
    )
    invoice_status = filters.ChoiceFilter(
        choices=(
            ("generated", "Generated"),
            ("billed", "billed"),
            ("paid", "Paid"),
        ),
        method="filter_invoice_status",
    )

    has_purchase_order = filters.BooleanFilter(method="filter_has_purchase_order")
    has_customer_order = filters.BooleanFilter(method="filter_has_customer_order")
    has_shipment = filters.BooleanFilter(method="filter_has_shipment")
    has_billing = filters.BooleanFilter(method="filter_has_billing")

    def filter_invoice_status(self, queryset, name, value):
        if value:
            if value == "generated":
                return queryset.filter(
                    Q(invoice_task_line__isnull=True)
                    | Q(invoice_task_line__invoice__status=BillStatusChoices.DRAFT)
                )
            elif value == "billed":
                return queryset.filter(
                    invoice_task_line__invoice__status=BillStatusChoices.APPROVED
                )
            elif value == "paid":
                return queryset.filter(
                    invoice_task_line__invoice__status=BillStatusChoices.PAID
                )
        return queryset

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

    def filter_due_period(self, queryset, name, value):
        today = localdate()
        week_start = today - timedelta(days=today.weekday())
        week_end = week_start + timedelta(days=6)

        if value == "this_week":
            return queryset.filter(
                due_at__date__gte=week_start,
                due_at__date__lte=week_end,
            )
        if value == "upcoming":
            return queryset.filter(due_at__date__gt=week_end)
        return queryset

    def filter_by_vertical(self, queryset, name, value):
        from django.db.models import Q

        from project.task_vertical import (
            all_mapped_vertical_roles,
            task_ids_with_confirmed_vertical,
            vertical_role_map,
        )

        vertical_roles = vertical_role_map()
        if value:
            queryset = queryset.filter(completed_at__isnull=True)
            values = [v.strip() for v in value if v]

            if "unassigned" in values:
                qs = queryset.filter(assignee__isnull=True)
                override_ids = task_ids_with_confirmed_vertical()
                if override_ids:
                    qs = qs.exclude(pk__in=override_ids)
                return qs
            elif "other" in values:
                override_ids = task_ids_with_confirmed_vertical()
                qs = queryset.filter(
                    assignee__isnull=False,
                ).exclude(
                    assignee__role__in=all_mapped_vertical_roles(),
                )
                if override_ids:
                    qs = qs.exclude(pk__in=override_ids)
                return qs
            elif any(v in vertical_roles for v in values):
                roles = []
                matched_verticals = []
                for v in values:
                    if v in vertical_roles:
                        matched_verticals.append(v)
                        roles.extend(vertical_roles[v])
                override_ids = task_ids_with_confirmed_vertical(matched_verticals)
                if override_ids:
                    return queryset.filter(
                        Q(assignee__role__in=roles) | Q(pk__in=override_ids)
                    )
                return queryset.filter(assignee__role__in=roles)

            return queryset

    def filter_has_parent(self, queryset, name, value):
        """
        true: show only subtasks
        false: show only main tasks (hide subtasks)
        none: return queryset
        """
        if value:
            return queryset.filter(parent__isnull=False)
        if value is False:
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

    def filter_has_purchase_order(self, queryset, name, value):
        return queryset.filter(purchase_order__isnull=not value)

    def filter_has_customer_order(self, queryset, name, value):
        return queryset.filter(customer_order__isnull=not value)

    def filter_has_shipment(self, queryset, name, value):
        return queryset.filter(shipment__isnull=not value)

    def filter_has_billing(self, queryset, name, value):
        return queryset.filter(billing__isnull=not value)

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
            "is_billable",
            "due_period",
            "due_at_after",
            "due_at_before",
        ]


class TaskSearchFilter(SearchFilter):
    search_param = "search"
    search_config = "simple"
    search_type = "websearch"
    min_rank = 0.50
    min_similarity = 0.60

    def filter_queryset(self, request, queryset, view):
        q = request.query_params.get(self.search_param, "").strip()
        if not q:
            return queryset
        query = SearchQuery(q, search_type="websearch", config="simple")
        queryset = (
            queryset.alias(
                name_text=Coalesce(
                    Cast("name", TextField()), Value(""), output_field=TextField()
                ),
                desc_text=Coalesce(
                    Cast("description_text", TextField()),
                    Value(""),
                    output_field=TextField(),
                ),
                vendor_name_text=Coalesce(
                    Cast("purchase_order__vendor__name", TextField()),
                    Value(""),
                    output_field=TextField(),
                ),
                po_code_text=Coalesce(
                    Cast("purchase_order__code", TextField()),
                    Value(""),
                    output_field=TextField(),
                ),
            )
            .annotate(
                search=(
                    SearchVector("name_text", weight="A", config="simple")
                    + SearchVector("desc_text", weight="B", config="simple")
                    + SearchVector("po_code_text", weight="C", config="simple")
                    + SearchVector("vendor_name_text", weight="D", config="simple")
                ),
                rank=SearchRank(F("search"), query, normalization=2),
                sim=Greatest(
                    TrigramSimilarity("name_text", q),
                    TrigramWordSimilarity(q, "desc_text"),
                    TrigramSimilarity("desc_text", q),
                    TrigramSimilarity("vendor_name_text", q),
                    TrigramSimilarity("po_code_text", q),
                ),
            )
            .filter(
                Q(rank__gte=self.min_rank)
                | Q(sim__gte=self.min_similarity)
                | Q(name__icontains=q)
                | Q(desc_text__icontains=q)
                | Q(id__icontains=q)
                | Q(project__client__name__icontains=q)
                | Q(project__client__company__name__icontains=q)
            )
        )
        return queryset.order_by("-rank", "-sim")


class TaskAssetFilterSet(BaseModelFilterSet):
    class Meta:
        model = TaskAsset
        fields = ["task", "entry_type"]


class ProjectProposalFilterSet(BaseModelFilterSet):
    is_action_required = filters.BooleanFilter(method="filter_is_action_required")
    company = filters.NumberFilter(field_name="project__client__company_id")

    class Meta:
        model = ProjectProposal
        fields = ["project", "company"]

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


class ProjectStageFilterSet(BaseModelFilterSet):
    class Meta:
        model = ProjectStage
        fields = ["project", "is_shown"]


class ProjectStageTemplateFilterSet(BaseModelFilterSet):
    class Meta:
        model = ProjectStageTemplate
        fields = ["work_type"]


class TimeTrackerFilterSet(BaseModelFilterSet):
    class Meta:
        model = TimeTracker
        fields = ["user", "task", "date", "is_active"]


class BillableTaskReportFilterSet(BaseModelFilterSet):
    created_at = filters.DateFromToRangeFilter()
    updated_at = filters.DateFromToRangeFilter()
    due_at = filters.DateFromToRangeFilter()
    project = filters.BaseCSVFilter(field_name="project", lookup_expr="in")
    status = filters.BaseCSVFilter(field_name="status", lookup_expr="in")

    client = filters.NumberFilter(field_name="project__client")

    is_timer_billable = filters.BooleanFilter(field_name="is_timer_billable")

    tracking_period = filters.DateFromToRangeFilter(method="filter_tracking_period")
    timer_date_range = filters.DateFromToRangeFilter(method="filter_tracking_period")
    cumulative_hours = FloatRangeFilter(field_name="cumulative_hours")

    def filter_tracking_period(self, queryset, name, value):
        return queryset

    class Meta:
        model = Task
        fields = [
            "project",
            "assignee",
            "assigned_by",
            "created_at",
            "updated_at",
            "due_at",
            "is_billable",
            "status",
            "cumulative_hours",
            "client",
        ]


class WorkloadFilterSet(BaseModelFilterSet):
    role = filters.CharFilter(field_name="role", lookup_expr="exact")
    user_ids = filters.BaseCSVFilter(field_name="id", lookup_expr="in")

    class Meta:
        model = User
        fields = ["role", "user_ids"]
