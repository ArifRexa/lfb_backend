from django_filters import rest_framework as filters
from app.utils.filters import BaseModelFilterSet
from user.models import User


class UserFilterSet(BaseModelFilterSet):
    user_role = filters.CharFilter(
        field_name="role"
    )  # TODO: REMOVE ONCE REMOVED FROM FRONTEND
    username = filters.CharFilter(lookup_expr="icontains")

    class Meta:
        model = User
        fields = ["user_role", "username", "superior", "role"]
