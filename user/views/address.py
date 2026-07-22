from app.utils.filters import client_company_audience_lookups
from app.utils.views import BaseModelViewSet
from user.filters import AddressFilterSet
from user.models import Address
from user.serializers.address import (
    AddressSerializer,
)


class AddressViewSet(BaseModelViewSet):
    queryset = Address.objects.all()
    serializer_class = AddressSerializer
    ordering_fields = [
        "id",
        "name",
        "phone",
        "email",
        "city",
        "state",
        "postal_code",
        "is_residential",
        "is_billing_address",
        "is_shipping_address",
        "created_at",
        "updated_at",
    ]
    ordering = ["name"]
    search_fields = [
        "name",
        "phone",
        "email",
        "address_line1",
        "city",
        "state",
        "postal_code",
    ]
    filterset_class = AddressFilterSet
    audience_lookups = client_company_audience_lookups("user")
