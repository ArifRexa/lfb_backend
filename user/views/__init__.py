from django.db.models import F
from django.db.models.functions import Concat, Lower
from django.db.models.functions.text import Value
from django.utils.decorators import method_decorator
from django.views.decorators.vary import vary_on_headers
from rest_framework import decorators, parsers, response
from rest_framework.authentication import TokenAuthentication
from rest_framework_simplejwt.authentication import JWTAuthentication

from app.utils.views import BaseModelViewSet
from user.cache import cache_clients_list
from user.constants import UserRoleChoices
from user.filters import UserFilterSet
from user.models import User
from user.serializers import (
    ClientUserListSerializer,
    MiniUserSerializer,
    PartialUserCreationSerializer,
    UserBasicInfoSerializer,
    UserImageUploadSerializer,
    UserSerializer,
)


class UserViewSet(BaseModelViewSet):
    queryset = User.objects.all()
    serializer_class = UserSerializer
    action_serializers = {
        "list": UserBasicInfoSerializer,
        "upload_image": UserImageUploadSerializer,
        "create_partial_user": PartialUserCreationSerializer,
        "get_subordinates": MiniUserSerializer,
        "get_clients": ClientUserListSerializer,
    }
    filterset_class = UserFilterSet
    ordering_fields = [
        "username",
        "name",
        "phone",
        "email",
        "dob",
        "image",
        "user_role",
        "last_login",
        "date_joined",
        "company__name",
    ]
    ordering_field_map = {
        "name": "name",
        "company_name": "company__name",
        "user_role_display": "user_role",
    }
    ordering = ["name"]
    search_fields = ["id", "code", "name", "email", "username"]

    @decorators.action(
        methods=["put"],
        detail=True,
        url_name="upload_image",
        url_path="upload-image",
        parser_classes=[
            parsers.MultiPartParser,
        ],
    )
    def upload_image(self, request, pk):
        target_user = self.get_object()
        serializer = self.get_serializer(
            data={"image": request.data.get("image")},
            context={**self.get_serializer_context(), "target_user": target_user},
        )
        serializer.is_valid(raise_exception=True)
        instance = serializer.save()
        return response.Response(serializer.to_representation(instance))

    @decorators.action(
        methods=["delete"],
        detail=True,
        url_name="delete_image",
        url_path="delete-image",
    )
    def delete_image(self, request, pk):
        user = self.get_object()
        if user.image:
            user.image.delete(save=False)
        user.image = None
        user.save()
        return response.Response(
            {"user": user.id, "image": None},
        )

    @decorators.action(
        methods=["get"],
        detail=False,
        url_name="me",
        url_path="me",
    )
    def me(self, request, *args, **kwargs):
        serializer = self.get_serializer(request.user)
        return response.Response(serializer.data)

    @decorators.action(
        methods=["post"],
        detail=False,
        url_path="partial-registration",
        permission_classes=[],
        authentication_classes=[],
    )
    def create_partial_user(self, request, *args, **kwargs):
        return super().create(request)

    @decorators.action(
        methods=["get"],
        detail=True,
        url_name="subordinates",
        url_path="subordinates",
    )
    def get_subordinates(self, request, pk, *args, **kwargs):
        """
        Get subordinates of a user.
        """
        page = self.paginate_queryset(self.get_queryset().filter(superior=pk))
        serializer = self.get_serializer(page, many=True)
        return self.get_paginated_response(serializer.data)

    @method_decorator(cache_clients_list)
    @decorators.action(
        methods=["get"],
        detail=False,
        authentication_classes=[TokenAuthentication, JWTAuthentication],
        url_path="clients",
    )
    def get_clients(self, request, *args, **kwargs):
        qs = self.filter_queryset(
            User.objects.prefetch_related("client_profile__memberships")
            .filter(
                superior=None,
                role__in=[
                    UserRoleChoices.CLIENT,
                    UserRoleChoices.COMPANY_ADMIN,
                    UserRoleChoices.COMPANY_MANAGER,
                ],
            )
            .order_by(Lower("name"), "id")
            .only(
                "id",
                "name",
                "image",
                "email",
                "username",
                "role",
                "is_shopify_inventory",
                "shopify_store_code",
                "tax_value",
                "tax_type",
                "service_markup_value",
                "service_markup_type",
                "revenue_type",
                "billing_type",
                "retainer_amount",
                "company",
                "is_active"
            )
        )
        qs = self.filter_queryset(qs)
        page = self.paginate_queryset(qs)
        return self.get_paginated_response(self.get_serializer(page, many=True).data)

    @decorators.action(
        methods=["get"],
        detail=False,
        url_path="public",
        url_name="public_user_info",
        permission_classes=[],
        authentication_classes=[],
    )
    def dev_auth_token(self, request, *args, **kwargs):
        qs = self.filter_queryset(
            self.get_queryset().values("id", "name", "email", "username", "role")
        )
        page = self.paginate_queryset(qs)
        return self.get_paginated_response(page)
