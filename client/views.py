from django.contrib.auth import get_user_model
from rest_framework import mixins, viewsets
from rest_framework_api_key.permissions import HasAPIKey

from app.utils.views import BaseModelViewSet
from client.filters import BrandKitFilterSet, ClientProfileFilterSet
from client.models import BrandKit
from client.serializers import (
    BrandKitPublicSerializer,
    BrandKitSerializer,
    ClientProfilePublicSerializer,
)
from user.constants import UserRoleChoices

User = get_user_model()


class BrandKitViewSet(BaseModelViewSet):
    serializer_class = BrandKitSerializer
    queryset = BrandKit.objects.all()
    filterset_class = BrandKitFilterSet


class ClientProfilePublicViewSet(
    mixins.ListModelMixin, mixins.RetrieveModelMixin, viewsets.GenericViewSet
):
    """
    Public API endpoint for client users information.
    Requires API key authentication.

    Queries from User model where role=CLIENT (includes all clients even without ClientProfile).

    Supports filtering by:
    - company_name (partial match - from ClientProfile if exists)
    - email (partial match)
    - name (partial match)

    Also supports search query: ?search=<term>
    """

    permission_classes = [HasAPIKey]
    serializer_class = ClientProfilePublicSerializer
    queryset = (
        User.objects.filter(is_active=True, role=UserRoleChoices.CLIENT)
        .select_related("client_profile")
        .order_by("-id")
    )
    filterset_class = ClientProfileFilterSet
    search_fields = ["name", "email", "client_profile__company_name"]
    ordering = ["-id"]


class BrandKitPublicViewSet(
    mixins.ListModelMixin, mixins.RetrieveModelMixin, viewsets.GenericViewSet
):
    """
    Public API endpoint for brand kits.
    Requires API key authentication.

    Supports filtering by:
    - user (user ID)
    - tone
    - design_style

    Also supports search query: ?search=<term>
    """

    permission_classes = [HasAPIKey]
    serializer_class = BrandKitPublicSerializer
    queryset = BrandKit.objects.filter(is_active=True)
    filterset_class = BrandKitFilterSet
    search_fields = ["tone", "design_style"]
    ordering = ["-id"]
