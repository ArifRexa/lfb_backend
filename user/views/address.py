from rest_framework import decorators, response

from app.utils.views import BaseModelViewSet
from user.constants import UserRoleChoices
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

    def get_queryset(self):

        qs = super().get_queryset()
        user = self.request.user
        if user and user.role == UserRoleChoices.CLIENT:
            qs = qs.filter(user=user)
        elif user and user.role in [
            UserRoleChoices.COMPANY_ADMIN,
            UserRoleChoices.COMPANY_MANAGER,
        ]:
            if user.company:
                qs = qs.filter(user__company=user.company)
            else:
                qs = qs.filter(user=user)
        return qs
