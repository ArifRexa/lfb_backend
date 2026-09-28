from django_filters import filters

from app.utils.filters import BaseModelFilterSet
from report.models import WeeklyStatusReport, WeeklyStatusReportItem


class WeeklyStatusReportFilter(BaseModelFilterSet):
    class Meta:
        model = WeeklyStatusReport
        fields = ["status"]


class WeeklyStatusReportItemFilter(BaseModelFilterSet):
    company = filters.NumberFilter(method="filter_company")

    def filter_company(self, queryset, name, value):
        return queryset.filter(client__company=value)

    class Meta:
        model = WeeklyStatusReportItem
        fields = [
            "report",
            "client",
            "section",
        ]
