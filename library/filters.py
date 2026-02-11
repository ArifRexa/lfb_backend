from app.utils.filters import BaseModelFilterSet
from django_filters import rest_framework as dj_filters
from library.models import Asset


class AssetFilterSet(BaseModelFilterSet):
    content_type = dj_filters.CharFilter(method="filter_content_type")

    def filter_content_type(self, queryset, name, value):
        if not value or "." not in value:
            return queryset.none()
        app_label, model = value.split(".", 1)
        return queryset.filter(
            content_type__app_label=app_label.lower(),
            content_type__model=model.lower(),
        )

    class Meta:
        model = Asset
        fields = [
            "content_type",
            "object_id",
        ]
