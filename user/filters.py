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
        fields = ["user_role", "username", "superior", "role", "is_active", "company"]

    def filter_superior(self, queryset, name, value):
        """* Keep the commented code for future usage. They might be needed later.
        this filter returns users who report to the given superior directly or indirectly.*"""
        # role_subordinates_table = {
        #     UserRoleChoices.OWNER: Q(
        #         role__in=[
        #             UserRoleChoices.PROJECT_MANAGER,
        #             UserRoleChoices.PRODUCTION_LEAD,
        #             UserRoleChoices.PHOTOGRAPHER_LEAD,
        #             UserRoleChoices.DESIGN_LEAD,
        #             UserRoleChoices.OTHER,
        #         ]
        #     ),
        #     UserRoleChoices.DESIGN_LEAD: Q(
        #         role__in=[
        #             UserRoleChoices.JR_DESIGNER,
        #             UserRoleChoices.PHOTOGRAPHER_LEAD,
        #             UserRoleChoices.JR_PHOTOGRAPHER,
        #             UserRoleChoices.OTHER,
        #         ]
        #     ),
        #     UserRoleChoices.PRODUCTION_LEAD: Q(
        #         role__in=[
        #             UserRoleChoices.JR_PRODUCTION,
        #             UserRoleChoices.PHOTOGRAPHER_LEAD,
        #             UserRoleChoices.JR_PHOTOGRAPHER,
        #             UserRoleChoices.OTHER,
        #         ]
        #     ),
        #     UserRoleChoices.PHOTOGRAPHER_LEAD: Q(
        #         role__in=[
        #             UserRoleChoices.JR_PHOTOGRAPHER,
        #             UserRoleChoices.OTHER,
        #         ]
        #     ),
        # }
        # filters = Q(superior=value)
        # if value:
        #     if superior := User.objects.filter(id=value).only("id", "role").first():
        #         if superior.role in role_subordinates_table:
        #             filters = filters | role_subordinates_table.get(superior.role)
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
    user = filters.CharFilter(method="filter_user")

    def filter_user(self, queryset, name, value):
        if value is None:
            return queryset
        value = value.strip()
        if not value:
            return queryset
        if value.lower() in {"null", "none"}:
            return queryset.filter(user__isnull=True)
        return queryset.filter(user=value)

    class Meta:
        model = Address
        fields = [
            "user",
            "is_billing_address",
            "is_shipping_address",
            "is_default_billing_address",
            "is_default_shipping_address",
            "is_residential",
        ]
