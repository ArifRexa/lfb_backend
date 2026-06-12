from social.models import Concept, Shoot
from app.utils.filters import BaseModelFilterSet
from django_filters import filters


class ConceptFilterSet(BaseModelFilterSet):
    class Meta:
        model = Concept
        fields = ["client", "batch", "status"]


class ShootFilterSet(BaseModelFilterSet):
    # Shoot day on the calendar (Shoot.date); exposed as scheduled_at_* query params.
    scheduled_at = filters.DateFromToRangeFilter()
    date = filters.DateFromToRangeFilter()

    class Meta:
        model = Shoot
        fields = ["client", "status"]
