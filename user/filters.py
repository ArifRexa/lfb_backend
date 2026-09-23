from django.db.models import Q
from django_filters import rest_framework as filters

from app.utils.filters import BaseModelFilterSet
from user.constants import UserRoleChoices
from user.models import Address, User


class UserFilterSet(BaseModelFilterSet):
    user_role = filters.CharFilter(
        field_name="role"
    )  # TODO: REMOVE ONCE REMOVED FROM FRONTEND
    username = filters.CharFilter(lookup_expr="icontains")
    superior = filters.NumberFilter(method="filter_superior")
    production_roles_only = filters.BooleanFilter(method="filter_production_roles_only")
    is_staff_only = filters.BooleanFilter(method="filter_is_staff_only")
    is_active = filters.BooleanFilter(field_name="is_active")

    class Meta:
        model = User
        fields = [
            "id",
            "name",
            "user_role",
            "username",
            "superior",
            "role",
            "is_active",
            "company",
        ]

    def filter_superior(self, queryset, name, value):
        """* Keep the commented code for future usage. They might be needed later.
        this filter returns users who report to the given superior directly or indirectly.*"""

        return queryset.filter(
            role__in=[
                UserRoleChoices.OWNER,
                UserRoleChoices.PROJECT_MANAGER,
                UserRoleChoices.PRODUCTION_LEAD,
                UserRoleChoices.PHOTOGRAPHER_LEAD,
                UserRoleChoices.DESIGN_LEAD,
                UserRoleChoices.OTHER,
                UserRoleChoices.JR_DESIGNER,
                UserRoleChoices.JR_PRODUCTION,
                UserRoleChoices.JR_PHOTOGRAPHER,
                UserRoleChoices.WAREHOUSE,
            ]
        )  # Temporary simplification to exclude CLIENT role users only.

    def filter_production_roles_only(self, queryset, name, value):
        """
        Limit queryset to production-related roles when enabled.
        """
        if value is True:
            return queryset.filter(
                role__in=[
                    UserRoleChoices.PRODUCTION_LEAD,
                    UserRoleChoices.JR_PRODUCTION,
                    UserRoleChoices.WAREHOUSE,
                    UserRoleChoices.OTHER,
                ]
            )
        return queryset

    def filter_is_staff_only(self, queryset, name, value):
        if value is True:
            return queryset.exclude(role=UserRoleChoices.CLIENT)
        return queryset


class AddressFilterSet(BaseModelFilterSet):
    client = filters.BaseCSVFilter(method="filter_user")
    company = filters.NumberFilter(field_name="user__company_id")

    def filter_user(self, queryset, name, value):
        if not value:
            return queryset
        if not isinstance(value, (list, tuple)):
            value = [value]

        tokens = [str(v).strip() for v in value if str(v).strip()]
        if not tokens:
            return queryset

        include_null = any(t.lower() in {"null", "none"} for t in tokens)
        user_ids = [t for t in tokens if t.lower() not in {"null", "none"}]

        q = Q()
        if user_ids:
            q |= Q(user__in=user_ids)
        if include_null:
            q |= Q(user__isnull=True)
        if not q:
            return queryset
        return queryset.filter(q)

    class Meta:
        model = Address
        fields = [
            "user",
            "company",
            "is_billing_address",
            "is_shipping_address",
            "is_default_billing_address",
            "is_default_shipping_address",
            "is_residential",
        ]
