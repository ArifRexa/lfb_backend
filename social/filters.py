from social.models import Concept, Shoot
from app.utils.filters import BaseModelFilterSet
from django_filters import filters


class ConceptFilterSet(BaseModelFilterSet):
    class Meta:
        model = Concept
        fields = ["client", "batch", "status"]


class ShootFilterSet(BaseModelFilterSet):
    date = filters.DateFromToRangeFilter()

    class Meta:
        model = Shoot
        fields = ["client", "date", "status"]
