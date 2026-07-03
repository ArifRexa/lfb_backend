from django.db.models import F
from django.db.models.functions import Concat
from django.db.models.functions.text import Value
from django.db.models.functions import Lower
from django.utils.decorators import method_decorator
from django.views.decorators.cache import cache_page
from django.views.decorators.vary import vary_on_headers
from rest_framework.authentication import TokenAuthentication
from rest_framework_simplejwt.authentication import JWTAuthentication
from app.utils.views import BaseModelViewSet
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
from rest_framework import decorators, parsers, response


class UserViewSet(BaseModelViewSet):
    queryset = User.objects.prefetch_related("client_profile").all()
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
        "user_full_name",
        "phone",
        "email",
        "dob",
        "image",
        "user_role",
        "last_login",
        "date_joined",
    ]
    ordering_field_map = {
        "full_name": "user_full_name",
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

    @method_decorator(cache_page(60 * 5))
    @decorators.action(
        methods=["get"],
        detail=False,
        authentication_classes=[TokenAuthentication, JWTAuthentication],
        url_path="clients",
    )
    def get_clients(self, request, *args, **kwargs):
        qs = self.filter_queryset(
            User.objects.prefetch_related("client_profile")
            .filter(superior=None, role=UserRoleChoices.CLIENT)
            .annotate(company_name=F("client_profile__company_name"))
            .order_by(Lower("name"), "id")
            .values(
                "id",
                "name",
                "image",
                "email",
                "username",
                "role",
                "company_name",
                "is_shopify_inventory",
                "shopify_store_code",
                "tax_value",
                "tax_type",
                "service_markup_value",
                "service_markup_type",
            )
        )
        qs = self.filter_queryset(qs)
        page = self.paginate_queryset(qs)
        return self.get_paginated_response(self.get_serializer(page, many=True).data)
