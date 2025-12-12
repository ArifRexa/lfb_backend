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
    class Meta:
        model = Order
        fields = ["client"]
