import re

from django.contrib.auth.hashers import make_password
from django.contrib.auth.models import Permission
from django.core.mail import send_mail, send_mass_mail
from django.db.models import Q
from rest_framework import serializers

from app import settings
from app.utils.serializers import (
    BaseModelSerializer,
    ExtendableModelSerializer,
)
from client.models import ClientMembership, ClientProfile
from user.constants import UserRoleChoices
from user.models import AccessHaltReasonChoices, Address, User


class UserPermissionSerializer(BaseModelSerializer):
    app = serializers.CharField(source="content_type.app_label")

    class Meta:
        model = Permission
        fields = ["id", "app", "name", "codename"]


class MiniUserSerializer(BaseModelSerializer):
    class Meta:
        model = User
        fields = [
            "id",
            "username",
            "name",
            "phone",
            "email",
            "dob",
            "image",
            "role",
            "is_active",
        ]
        ignore_always_exclude_fields = ["is_active"]


class ClientMembershipSerializer(BaseModelSerializer):
    class Meta:
        model = ClientMembership
        fields = "__all__"


class ClientProfileSerializer(BaseModelSerializer):
    client_members = ClientMembershipSerializer(
        source="memberships",
        many=True,
        read_only=True,
    )

    class Meta:
        model = ClientProfile
        fields = "__all__"


class UserSerializer(ExtendableModelSerializer):
    client_profile = serializers.SerializerMethodField()

    extend_field_serializers = {
        "permissions": UserPermissionSerializer(
            many=True,
            source="user_permissions",
        ),
    }

    @property
    def representor_serializers(self):
        # if getattr(self.context.get("view"), "action", None) != "me":
        #     return {}

        from client.serializers import ClientShopRoleSerializer, CompanySerializer

        return {
            "client_shop_role": ClientShopRoleSerializer,
            "company": CompanySerializer,
        }

    class Meta:
        model = User
        exclude = [
            "user_permissions",
            "groups",
        ]
        extra_kwargs = {
            "password": {"write_only": True},
            "is_active": {"default": True},
        }
        read_only_fields = ["revenue_type"]
        ignore_always_exclude_fields = ["is_active"]

    def get_client_profile(self, obj):
        if obj.role != UserRoleChoices.CLIENT:
            return None

        profile = (
            ClientProfile.objects.filter(
                Q(user=obj) | Q(memberships__user=obj, memberships__is_active=True)
            )
            .prefetch_related("memberships")
            .distinct()
            .first()
        )
        return (
            ClientProfileSerializer(profile, context=self.context).data
            if profile
            else None
        )

    def validate(self, attrs):
        valid_data = super().validate(attrs)
        if "password" in valid_data:
            valid_data["password"] = make_password(valid_data.get("password"))
        return valid_data


class UserImageUploadSerializer(serializers.Serializer):
    image = serializers.ImageField(allow_null=True)

    def save(self, **kwargs):
        user = self.context["target_user"]
        user.image = self.validated_data.get("image")
        user.save()
        self.instance = {"user": user, "image": user.image.url}
        return self.instance

    def to_representation(self, instance):
        request = self.context.get("request")
        user = instance["user"]
        image_url = instance.get("image") or (user.image.url if user.image else None)
        if request and image_url:
            image_url = request.build_absolute_uri(image_url)
        return {"user": user.id, "image": image_url}


class PartialUserCreationSerializer(BaseModelSerializer):
    """
    A serializer to create user (Generally Users who show interest in using the app).
    """

    class Meta:
        model = User
        fields = [
            "name",
            "dob",
            "phone",
            "address",
            "email",
        ]
        extra_kwargs = {"address": {"required": False, "allow_blank": True}}

    def create(self, validated_data):
        # validated_data["is_active"] = False
        # validated_data["access_halt_reason"] = (
        #     AccessHaltReasonChoices.APPLICATION_PENDING
        # )
        # validated_data["username"] = generate_username(validated_data["name"])
        user: User = super().create(validated_data)

        # notify admins about the new registration
        admin_emails = (
            User.objects.filter(notify_on_user_reg=True, is_active=True)
            .filter(
                Q(role__in=[UserRoleChoices.ADMIN, UserRoleChoices.SUPER_ADMIN])
                | Q(is_superuser=True)
                | Q(is_staff=True)
            )
            .values_list("email", flat=True)
        )
        # send_mail(
        #     subject="New User Registration",
        #     message=f"A new user by the username {user.username} has been registered on the platform. Please review and activate their account.",
        #     from_email=settings.DEFAULT_FROM_EMAIL,
        #     recipient_list=list(admin_emails),
        # )
        return user


class UserBasicInfoSerializer(BaseModelSerializer):
    class Meta:
        model = User
        fields = ["id", "name", "image", "email", "role", "is_active", "last_login"]
        ignore_always_exclude_fields = ["is_active"]


class ClientUserListSerializer(BaseModelSerializer):
    company_name = serializers.CharField(read_only=True, source="company.name")
    client_profile = ClientProfileSerializer(read_only=True)

    @property
    def representor_serializers(self):
        from client.serializers import CompanySerializer

        return {
            "company": CompanySerializer,
        }

    class Meta:
        model = User
        fields = [
            "id",
            "name",
            "image",
            "email",
            "username",
            "company",
            "company_name",
            "role",
            "is_active",
            "is_shopify_inventory",
            "shopify_store_code",
            "tax_value",
            "tax_type",
            "service_markup_value",
            "service_markup_type",
            "revenue_type",
            "billing_type",
            "retainer_amount",
            "client_profile",
        ]
        ignore_always_exclude_fields = ["is_active"]


class AddressSerializer(BaseModelSerializer):
    class Meta:
        model = Address
        fields = "__all__"
