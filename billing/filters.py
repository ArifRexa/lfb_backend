"""
Filters for billing app.
"""

import django_filters
from django.contrib.postgres.aggregates import ArrayAgg
from django.db import models
from django.db.models import Case, Exists, F, OuterRef, Q, Sum, When
from django.utils import timezone
from django_filters import rest_framework as filters

from app.utils.filters import BaseModelFilterSet
from billing.constants import BillStatusChoices
from billing.models import Bill, InvoiceAsset, PayableBill
from project.constants import ProjectStatusChoices
from project.models import Project, Task
from user.constants import UserRoleChoices
from user.models import User


class InvoiceFilterSet(BaseModelFilterSet):
    """FilterSet for Bill model with query parameters."""

    status = filters.BaseCSVFilter(field_name="status", lookup_expr="in")
    client = filters.BaseCSVFilter(method='filter_client')
    company = filters.NumberFilter(field_name="client__company_id")
    overdues_invoice = filters.BooleanFilter(method="filter_overdues_invoice")

    def filter_client(self, queryset, name, value):
        if not value:
            return queryset
        if not isinstance(value, (list, tuple)):
            value = [value]
        clients = User.objects.only("id", "role", "company_id").filter(pk__in=value)
        if not clients:
            return queryset.none()
        q = Q()
        for client in clients:
            if client.role != UserRoleChoices.CLIENT and client.company_id:
                q |= Q(client__company_id=client.company_id)
            else:
                q |= Q(client_id=client.id)
        return queryset.filter(q)

    def filter_overdues_invoice(self, queryset, name, value):
        if value is not True:
            return queryset
        return queryset.filter(due_date__lte=timezone.localdate()).exclude(
            status__in=[BillStatusChoices.PAID, BillStatusChoices.CANCELLED]
        )

    class Meta:
        model = Bill
        fields = [
            "client",
            "company",
            "project",
            "order",
            "status",
            "is_mailed",
            "bill_date",
            "due_date",
            "created_at",
            "overdues_invoice",
        ]
        filter_overrides = {
            models.DateField: {
                "filter_class": django_filters.DateFromToRangeFilter,
            },
        }


class PayableBillFilterSet(django_filters.FilterSet):
    class Meta:
        model = PayableBill
        fields = ["status"]


class InvoiceAssetFilterSet(BaseModelFilterSet):
    class Meta:
        model = InvoiceAsset
        fields = ["invoice", "is_email_attachment"]


class BillableProjectFilterSet(BaseModelFilterSet):
    status = django_filters.ChoiceFilter(
        method="filter_by_status",
        choices=[
            ("almost_ready_to_bill", "Almost Ready To Bill"),
            ("billable", "Billable"),
            ("billed", "Billed"),
            ("paid", "Paid"),
            ("cancelled", "Cancelled"),
        ],
    )

    def filter_by_status(self, queryset, name, value):
        if value:
            queryset = queryset.alias(
                has_billable_task=Exists(
                    Task.objects.filter(
                        project_id=OuterRef("pk"),
                        invoice_task_line__isnull=True,
                        is_billable=True,
                    )
                ),
                total_paid=Sum("latest_invoice__payments__amount"),
                is_paid=Case(
                    When(Q(total_paid=F("latest_invoice__total_amount")), then=True),
                    default=False,
                ),
            )
            if value == "almost_ready_to_bill":
                return queryset.annotate(
                    related_tasks=ArrayAgg(
                        F("tasks__name"),
                        filter=Q(
                            tasks__is_billable=True,
                            tasks__invoice_task_line__isnull=True,
                        ),
                        distinct=True,
                    ),
                ).filter(has_billable_task=True)
            elif value == "billable":
                return queryset.annotate(
                    related_tasks=ArrayAgg(
                        F("latest_invoice__task_lines__task__name"),
                        filter=Q(latest_invoice__task_lines__task__name__isnull=False),
                        distinct=True,
                    ),
                ).filter(
                    Q(status=ProjectStatusChoices.BILLABLE)
                    | Q(latest_invoice__status=BillStatusChoices.DRAFT)
                    & ~(
                        Q(latest_invoice__status=BillStatusChoices.APPROVED)
                        | Q(status=ProjectStatusChoices.BILLED)
                    )
                    & ~(
                        Q(latest_invoice__status=BillStatusChoices.PAID)
                        | Q(status=ProjectStatusChoices.PAID)
                    )
                )
            elif value == "billed":
                return (
                    queryset.exclude(is_paid=True)
                    .annotate(
                        related_tasks=ArrayAgg(
                            F("latest_invoice__task_lines__task__name"),
                            filter=Q(
                                latest_invoice__task_lines__task__name__isnull=False
                            ),
                            distinct=True,
                        ),
                    )
                    .filter(
                        Q(status=ProjectStatusChoices.BILLED)
                        | Q(
                            latest_invoice__status__in=[
                                BillStatusChoices.APPROVED,
                                BillStatusChoices.SENT,
                            ]
                        )
                    )
                )
            elif value == "paid":
                return queryset.filter(
                    Q(status=ProjectStatusChoices.PAID)
                    | Q(
                        latest_invoice__status__in=[
                            BillStatusChoices.PAID,
                            BillStatusChoices.DEPOSITED,
                        ]
                    )
                    | Q(is_paid=True)
                )
            elif value == "cancelled":
                return queryset.filter(
                    Q(latest_invoice__status__in=[BillStatusChoices.CANCELLED])
                )
        return queryset

    class Meta:
        model = Project
        fields = ["status"]


class BillableTaskFilterSet(BaseModelFilterSet):
    class Meta:
        model = Task
        fields = ["project"]
