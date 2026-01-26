from rest_framework import decorators, response
from app.utils.views import BaseModelViewSet
from user.models import Address
from user.serializers.address import (
    AddressCreateUpdateSerializer,
    AddressListSerializer,
    AddressSerializer,
)


class AddressViewSet(BaseModelViewSet):
    queryset = Address.objects.all()
    serializer_class = AddressSerializer
    action_serializers = {
        "list": AddressListSerializer,
        "create": AddressCreateUpdateSerializer,
        "update": AddressCreateUpdateSerializer,
        "partial_update": AddressCreateUpdateSerializer,
    }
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
    ordering = ["-created_at"]
    search_fields = ["name", "phone", "email", "address_line1", "city", "state", "postal_code"]