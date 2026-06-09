from django.contrib.contenttypes.models import ContentType
from django.db.models import Q
from django_filters import rest_framework as filters

from activity_log.constants import ActivityType
from activity_log.models import ActivityLog
from app.utils.filters import BaseModelFilterSet


class ActivityLogFilterSet(BaseModelFilterSet):
    content_type = filters.CharFilter(method="filter_content_type")
    object_id = filters.NumberFilter(field_name="object_id")
    activity_type = filters.ChoiceFilter(choices=ActivityType.choices)
    project_id = filters.NumberFilter(method="filter_project_id")

    def filter_content_type(self, queryset, name, value):
        if value is None or value == "":
            return queryset
        if str(value).isdigit():
            return queryset.filter(content_type_id=int(value))
        try:
            content_type = ContentType.objects.get(model=str(value).lower())
        except ContentType.DoesNotExist:
            return queryset.none()
        return queryset.filter(content_type=content_type)

    def filter_project_id(self, queryset, name, value):
        if value is None:
            return queryset

        from billing.models import Invoice
        from client.models import Order
        from project.models import Project, Task
        from quoting.models import Quote

        project_content_type = ContentType.objects.get_for_model(Project)
        related_filters = Q(content_type=project_content_type, object_id=value)

        for model in (Task, Quote, Invoice, Order):
            content_type = ContentType.objects.get_for_model(model)
            related_ids = model.objects.filter(project_id=value).values_list("pk", flat=True)
            if related_ids:
                related_filters |= Q(content_type=content_type, object_id__in=related_ids)

        return queryset.filter(related_filters)

    class Meta:
        model = ActivityLog
        fields = ["content_type", "object_id", "activity_type", "project_id"]
