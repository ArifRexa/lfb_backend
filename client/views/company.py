from app.utils.views import BaseModelViewSet
from client.filters import CompanyFilterSet
from client.models import Company
from client.serializers import CompanySerializer


class CompanyViewSet(BaseModelViewSet):
    queryset = Company.objects.all()
    serializer_class = CompanySerializer
    filterset_class = CompanyFilterSet
    ordering = ["name"]
    search_fields = ["id", "name", "email", "address", "website"]
