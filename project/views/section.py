from django_filters.rest_framework import DjangoFilterBackend
from drf_spectacular.utils import extend_schema
from rest_framework import decorators, response

from app.utils.filters import (
    AudienceFilter,
    ProximityOrderingFilter,
    SearchFilter,
    ExtendedSearchFilter,
)
from app.utils.views import BaseModelViewSet

from project.filters import SectionFilterSet
from project.models import Task
from project.models.task import Section
from project.serializers.section import SectionSerializer


@extend_schema(tags=["Sections"])
class SectionViewSet(BaseModelViewSet):
    queryset = Section.objects.prefetch_related('section')
    serializer_class = SectionSerializer
    filterset_class = SectionFilterSet
    filter_backends = [
        AudienceFilter,
        DjangoFilterBackend,
        ExtendedSearchFilter,
        AudienceFilter,
        ProximityOrderingFilter,
    ]
    ordering = ["name"]
    ordering_fields = [
        "name",
        "created_at",
    ]

    search_fields = ["name"]