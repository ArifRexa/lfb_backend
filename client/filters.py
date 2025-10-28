from django.contrib.auth import get_user_model
from django_filters import rest_framework as filters

from app.utils.filters import BaseModelFilterSet
from client.models import BrandKit

User = get_user_model()


class BrandKitFilterSet(BaseModelFilterSet):
    class Meta:
        model = BrandKit
        fields = ["user", "tone", "design_style"]


class ClientProfileFilterSet(BaseModelFilterSet):
    """FilterSet for Client Users - filters on User model with CLIENT role."""

    company_name = filters.CharFilter(
        field_name="client_profile__company_name", lookup_expr="icontains"
    )
    email = filters.CharFilter(lookup_expr="icontains")
    name = filters.CharFilter(lookup_expr="icontains")

    class Meta:
        model = User
        fields = ["company_name", "email", "name"]
