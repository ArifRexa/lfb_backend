from django.contrib.auth import get_user_model
from django.db.models import F, Q
from django_filters import rest_framework as filters

from app.utils.filters import BaseModelFilterSet, FloatRangeFilter
from client.models import (
    BrandKit,
    Company,
    Order,
    OrderItem,
    ProductSubstitute,
    RestockSuggestion,
    RestockSuggestionItem,
    Shipment,
)
from project.models import Project, Task
from user.constants import UserRoleChoices
from user.models import ClientUser

User = get_user_model()


class BrandKitFilterSet(BaseModelFilterSet):
    class Meta:
        model = BrandKit
        fields = ["user", "tone", "design_style"]


class CompanyFilterSet(BaseModelFilterSet):
    class Meta:
        model = Company
        fields = ["email", "website"]


class ActionRequiredTaskFilterSet(BaseModelFilterSet):
    company = filters.ModelChoiceFilter(
        queryset=Company.objects.all(), method="filter_company"
    )

    def filter_company(self, queryset, name, value):
        return queryset.filter(
            Q(project__client__company=value)
            | Q(parent__project__client__company=value)
        )

    class Meta:
        model = Task
        fields = ["company"]


class OrderFilterSet(BaseModelFilterSet):
    is_confirmed = filters.BooleanFilter(method="filter_is_confirmed")
    status = filters.BaseCSVFilter(field_name="status", lookup_expr="in")
    client = filters.BaseCSVFilter(field_name="client", lookup_expr="in")
    company = filters.NumberFilter(field_name="client__company_id")

    def filter_is_confirmed(self, queryset, name, value):
        if value:
            return queryset.filter(confirmed_at__isnull=False)
        return queryset.filter(confirmed_at__isnull=True)

    has_task = filters.BooleanFilter(
        field_name="task",
        lookup_expr="isnull",
        exclude=True,
    )

    class Meta:
        model = Order
        fields = ["client", "company", "is_confirmed", "project", "status", "task"]


class OrderItemFilterSet(BaseModelFilterSet):
    client = filters.NumberFilter(method="filter_by_client")
    project = filters.NumberFilter(method="filter_by_project")
    is_order_completed = filters.BooleanFilter(method="filter_is_order_completed")
    product_supplier = filters.NumberFilter(method="filter_by_product_supplier")

    def filter_by_product_supplier(self, queryset, name, value):
        if value:
            return queryset.filter(
                Q(product__supplier=value)
                | Q(product__parent__supplier=value)
                | Q(product__parent__parent__supplier=value)
            )

    def filter_is_order_completed(self, queryset, name, value):
        if value:
            return queryset.filter(order__delivered_at__isnull=False)
        elif value is False:
            return queryset.filter(order__delivered_at__isnull=True)

    def filter_by_client(self, queryset, name, value):
        if value:
            return queryset.filter(Q(order__client=value))

    def filter_by_project(self, queryset, name, value):
        if value:
            return queryset.filter(Q(order__project=value))

    class Meta:
        model = OrderItem
        fields = ["is_order_completed", "order"]


class ShipmentFilterSet(BaseModelFilterSet):
    has_task = filters.BooleanFilter(field_name="task", exclude=True)
    client = filters.BaseCSVFilter(field_name="client", lookup_expr="in")
    company = filters.NumberFilter(field_name="client__company_id")

    class Meta:
        model = Shipment
        fields = ["tracking_number", "order", "client", "company", "task"]


class RestockSuggestionFilterSet(BaseModelFilterSet):
    date = filters.DateFromToRangeFilter()
    company = filters.NumberFilter("client__company_id")
    client = filters.BaseCSVFilter(field_name="client", lookup_expr="in")

    class Meta:
        model = RestockSuggestion
        fields = ["client", "client_id", "status", "date", "company"]


class RestockSuggestionItemFilterSet(BaseModelFilterSet):
    restock_suggestion = filters.NumberFilter()
    product = filters.NumberFilter()
    is_active = filters.BooleanFilter()
    reject_reason = filters.CharFilter()
    status = filters.CharFilter(field_name="restock_suggestion__status")
    client = filters.NumberFilter(field_name="restock_suggestion__client")

    class Meta:
        model = RestockSuggestionItem
        fields = [
            "restock_suggestion",
            "product",
            "is_active",
            "reject_reason",
            "status",
            "client",
        ]


class ProductSubstituteFilterSet(BaseModelFilterSet):
    product = filters.BaseCSVFilter(field_name="product", lookup_expr="in")
    substitute = filters.BaseCSVFilter(field_name="substitute", lookup_expr="in")
    is_active = filters.BooleanFilter()
    client = filters.NumberFilter(field_name="product__client")
    company = filters.NumberFilter(field_name="product__company")

    class Meta:
        model = ProductSubstitute
        fields = [
            "product",
            "substitute",
            "is_active",
            "client",
            "company",
        ]


class ClientProjectTimeTrackingReportFilterSet(BaseModelFilterSet):
    updated_at = filters.DateFromToRangeFilter()
    cumulative_hours = FloatRangeFilter(field_name="cumulative_hours")
    client = filters.BaseCSVFilter(field_name="client", lookup_expr="in")
    status = filters.BaseCSVFilter(field_name="status", lookup_expr="in")

    class Meta:
        model = Project
        fields = [
            "client",
            "status",
            "id",
            "name",
            "created_at",
            "updated_at",
            "cumulative_hours",
        ]
