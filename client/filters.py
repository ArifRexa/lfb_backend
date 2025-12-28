from django.contrib.auth import get_user_model
from django_filters import rest_framework as filters

from app.utils.filters import BaseModelFilterSet
from client.models import BrandKit, Order

User = get_user_model()


class BrandKitFilterSet(BaseModelFilterSet):
    class Meta:
        model = BrandKit
        fields = ["user", "tone", "design_style"]


class OrderFilterSet(BaseModelFilterSet):
    is_confirmed = filters.BooleanFilter(method="filter_is_confirmed")

    def filter_is_confirmed(self, queryset, name, value):
        if value:
            return queryset.filter(confirmed_at__isnull=False)
        return queryset.filter(confirmed_at__isnull=True)

    class Meta:
        model = Order
        fields = ["client"]
