import operator
from functools import reduce
from typing import Callable

from django import forms
from django.db.models import (
    Case,
    DateField,
    DateTimeField,
    DurationField,
    ExpressionWrapper,
    F,
    IntegerField,
    Q,
    Value,
    When,
)
from django.db.models.functions import Abs, Extract, Now
from django_filters import filters as django_filters
from django_filters import rest_framework as dj_filters
from rest_framework.filters import BaseFilterBackend, OrderingFilter
from rest_framework.filters import SearchFilter as SearchFilter_

from app.utils.mixins.models import NameModelMixin


class BaseModelFilterSet(dj_filters.FilterSet):
    created_at = dj_filters.DateFromToRangeFilter()

    class Meta:
        abstract = True


class FloatRangeField(django_filters.RangeField):
    def __init__(self, *args, **kwargs):
        super().__init__(
            fields=(forms.FloatField(), forms.FloatField()),
            *args,
            **kwargs,
        )


class FloatRangeFilter(django_filters.RangeFilter):
    """Range filter for float bounds (supports decimal query params).

    Uses gte/lte instead of __range so annotated float columns on values()
    querysets filter correctly.
    """

    field_class = FloatRangeField

    def filter(self, qs, value):
        if not value:
            return qs
        if value.start is not None:
            qs = qs.filter(**{f"{self.field_name}__gte": float(value.start)})
        if value.stop is not None:
            qs = qs.filter(**{f"{self.field_name}__lte": float(value.stop)})
        return qs


class SearchFilter(SearchFilter_):
    def get_search_fields(self, view, request):
        fields = super().get_search_fields(view, request) or list()
        fields.append("id")
        fields = set(fields)
        model = None
        if serializer := getattr(view, "serializer_class", None):
            if hasattr(serializer, "Meta") and hasattr(
                serializer.Meta,
                "model",
            ):
                model = serializer.Meta.model
                if issubclass(model, NameModelMixin):
                    fields = fields.union(["name"])
        if field_from_querystring := request.query_params.get("search_fields"):
            fields = fields.union(
                [
                    search_field.strip()
                    for search_field in field_from_querystring.split(",")
                ]
            )
        return fields


def company_audience_q(client_path: str = "client"):
    """Return an AudienceFilterFn for COMPANY_ADMIN / COMPANY_MANAGER."""

    def _q(user) -> Q:
        if getattr(user, "company", None):
            return Q(**{f"{client_path}__company": user.company})
        return Q(**{client_path: user})

    return _q


def client_company_audience_lookups(client_path: str = "client") -> dict:
    """Standard CLIENT + company-role audience_lookups for AudienceFilter."""
    from user.constants import UserRoleChoices

    return {
        UserRoleChoices.CLIENT: client_path,
        UserRoleChoices.COMPANY_ADMIN: company_audience_q(client_path),
        UserRoleChoices.COMPANY_MANAGER: company_audience_q(client_path),
    }


def scope_queryset_for_client_company(qs, user, client_path: str = "client"):
    """Apply CLIENT / COMPANY_ADMIN / COMPANY_MANAGER scoping outside AudienceFilter."""
    from user.constants import UserRoleChoices

    if not user:
        return qs
    role = getattr(user, "role", None)
    lookups = client_company_audience_lookups(client_path)
    if role not in lookups:
        return qs
    lookup = lookups[role]
    if isinstance(lookup, Callable):
        return qs.filter(lookup(user))
    return qs.filter(**{lookup: user})


class AudienceFilter(BaseFilterBackend):
    def filter_queryset(self, request, queryset, view, **kwargs):
        """
        Docstring for filter_queryset
        :param kwargs: [audience_lookup]
        """
        if not view.authentication_classes:  # if view doesn't have auth enforced, no need to check for audience. the view is open for all
            return queryset
        user = request.user
        audience_lookups = kwargs.get("audience_lookups", {})
        if not audience_lookups and hasattr(view, "audience_lookups"):
            audience_lookups = view.audience_lookups
        # if the user role is found in the audience_lookups of the view, filter the queryset accordingly
        if audience_lookups and user.role in audience_lookups:
            if isinstance(audience_lookups[user.role], Callable):
                "if the entry is a function, preferably lambda function. i.e. lambda user: Q(created_by=user), pass user as the first param"
                return queryset.filter(audience_lookups[user.role](user))
            return queryset.filter(**{audience_lookups[user.role]: user})
        return queryset


class ExtendedSearchFilter(SearchFilter):
    """
    Custom SearchFilter that applies default DRF search_fields filtering,
    then ORs additional conditions for selected fields.
    """

    extra_search_fields = []  # override this in the view

    def filter_queryset(self, request, queryset, view):
        # Let DRF apply its normal filtering
        queryset = super().filter_queryset(request, queryset, view)

        search_terms = self.get_search_terms(request)
        extra_fields = getattr(view, "extra_search_fields", self.extra_search_fields)

        if not search_terms or not extra_fields:
            return queryset

        # Build OR filter across selected extra fields & search terms
        or_filter = reduce(
            operator.or_,
            (
                reduce(
                    operator.or_,
                    (Q(**{f"{field}__icontains": term}) for field in extra_fields),
                )
                for term in search_terms
            ),
        )

        # Combine results with OR so you include matches from extra fields
        return (queryset | view.queryset.filter(or_filter)).distinct()


class ProximityOrderingFilter(OrderingFilter):
    """
    OrderingFilter with nulls-last behavior and "=" support for date proximity.
    """

    def remove_invalid_fields(self, queryset, fields, view, request):
        valid_fields = [
            item[0]
            for item in self.get_valid_fields(queryset, view, {"request": request})
        ]

        def term_valid(term):
            if term.startswith("-") or term.startswith("="):
                term = term[1:]
            return term in valid_fields

        return [term for term in fields if term_valid(term)]

    def filter_queryset(self, request, queryset, view):
        ordering = self.get_ordering(request, queryset, view)
        if not ordering:
            return queryset

        fields = []
        for field in ordering:
            if field.startswith("="):
                field_name = field[1:]
                if field_name.startswith("-"):
                    field_name = field_name[1:]

                model_field = queryset.model._meta.get_field(field_name)
                if isinstance(model_field, (DateField, DateTimeField)):
                    time_from_now = ExpressionWrapper(
                        F(field_name) - Now(), output_field=DurationField()
                    )
                    queryset = queryset.annotate(
                        _time_from_now=time_from_now,
                        _seconds_from_now=Abs(Extract(time_from_now, "epoch")),
                    )
                    fields.append(F("_seconds_from_now").asc(nulls_last=True))
                    continue

            if field.startswith("-"):
                fields.append(F(field[1:]).desc(nulls_last=True))
            else:
                fields.append(F(field).asc(nulls_last=True))

        return queryset.order_by(*fields)
