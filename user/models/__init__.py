from typing import Any

from django.contrib.auth.base_user import AbstractBaseUser
from django.contrib.auth.models import PermissionsMixin
from django.contrib.auth.models import UserManager as UserManager_
from django.contrib.auth.validators import UnicodeUsernameValidator
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import models
from django.utils.translation import gettext_lazy as _
from pydantic import ValidationError as PydanticValidationError
from rest_framework.exceptions import ValidationError

from app.utils import convert_to_webp
from app.utils.mixins.models import ModelMixin
from client.constants import ClientBillingTypeChoices, ClientRevenueTypeChoices
from user.constants import (
    AccessHaltReasonChoices,
    ClientTypeChoices,
    DashboardRoleChoices,
    UserRoleChoices,
    ValueTypeChoices,
)
from user.schemas import UserAdditionalInfo
from user.validators import validate_additional_roles


class UserManager(UserManager_):
    def create_user(self, username, email=None, password=None, **extra_fields):
        return self._create_user(username, email, password, **extra_fields)

    def create_superuser(
        self,
        username: str,
        email: str | None,
        password: str | None,
        **extra_fields: Any,
    ) -> Any:
        extra_fields.setdefault("role", UserRoleChoices.SUPER_ADMIN.value)
        return self._create_user(username, email, password, **extra_fields)


class ClientManger(UserManager):
    def get_queryset(self) -> models.QuerySet:
        return (
            super()
            .get_queryset()
            .filter(
                role__in=[
                    UserRoleChoices.CLIENT,
                    UserRoleChoices.COMPANY_ADMIN,
                    UserRoleChoices.COMPANY_MANAGER,
                ]
            )
        )


class User(ModelMixin, AbstractBaseUser, PermissionsMixin):
    username_validator = UnicodeUsernameValidator()
    name = models.CharField(max_length=255)
    username = models.CharField(
        _("username"),
        max_length=150,
        unique=True,
        help_text=_(
            "Required. 150 characters or fewer. Letters, digits and @/./+/-/_ only."
        ),
        validators=[username_validator],
        error_messages={
            "unique": _("A user with that username already exists."),
        },
    )
    email = models.EmailField(_("email address"), unique=True)
    image = models.ImageField(upload_to="user/users/", null=True, blank=True)
    phone = models.CharField(max_length=20, unique=True, null=True, blank=True)
    dob = models.DateField(null=True, blank=True)
    role = models.CharField(
        max_length=20, choices=UserRoleChoices.choices, blank=True, default=""
    )
    dashboard_role = models.CharField(
        max_length=50,
        choices=DashboardRoleChoices.choices,
        default="",
        null=True,
        blank=True,
    )
    address = models.TextField(default="", blank=True)
    email_verified_at = models.DateTimeField(null=True, blank=True)

    # instead of using org-employee model, we use a foreign key to the same user model. This allows us to create a hierarchy of users within the same organization.
    # The superior field is a foreign key to the User model itself, and the related_name attribute is set to "subordinates" so that we can easily access all subordinates of a given user.
    superior = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="subordinates",
    )

    access_halt_reason = models.CharField(
        blank=True,
        default="",
        choices=AccessHaltReasonChoices.choices,
        help_text="Reason for halting the access of the user. Leave empty if no halt. ",
    )
    ahr_desc = models.TextField(
        help_text="Description why the access is halted for cases like Banned, etc.",
        blank=True,
        default="",
        verbose_name="Access Halt Reason Description",
    )

    billing_type = models.CharField(
        max_length=20,
        choices=ClientBillingTypeChoices.choices,
        help_text="billing type",
        default="",
        blank=True,
    )

    retainer_amount = models.DecimalField(
        max_digits=10,
        decimal_places=3,
        null=True,
        blank=True,
        help_text="billing amount",
    )

    revenue_type = models.CharField(
        max_length=20,
        choices=ClientRevenueTypeChoices.choices,
        default=ClientRevenueTypeChoices.CASH,
        help_text=(
            "How invoice value is classified in profitability reports: cash, "
            "pro bono, or barter."
        ),
    )

    is_shopify_inventory = models.BooleanField(
        default=False, help_text="whether inventory is maintained by shopify or not"
    )
    shopify_store_code = models.CharField(max_length=255, default="", blank=True)

    tax_value = models.DecimalField(max_digits=10, decimal_places=3, default=0)
    tax_type = models.CharField(
        max_length=20,
        choices=ValueTypeChoices.choices,
        default=ValueTypeChoices.PERCENTAGE,
    )

    service_markup_value = models.DecimalField(
        max_digits=10, decimal_places=3, default=0
    )
    service_markup_type = models.CharField(
        max_length=20, choices=ValueTypeChoices.choices, default=ValueTypeChoices.AMOUNT
    )
    # WF16: invoice due-date window, in days. Default Net 30.
    payment_terms_days = models.PositiveIntegerField(default=30)
    code = models.CharField(unique=True, max_length=34, null=True, blank=True)

    company = models.ForeignKey(
        "client.Company",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="users",
        help_text="Company this client belongs to",
        verbose_name="Company",
    )
    has_social_contract = models.BooleanField(
        default=False,
        help_text="Whether the client has a social contetnts available for them",
    )

    additional_roles = models.JSONField(
        default=dict,
        help_text="Additional roles for the user",
        validators=[validate_additional_roles],
        null=True,
        blank=True,
    )

    client_shop_role = models.ForeignKey(
        "client.clientShopRole",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="users",
        help_text="Additional role assigned to this client user",
    )

    additional_info = models.JSONField(
        default=dict,
        help_text="Additional user information, including Toast store identifier",
        blank=True,
        null=True,
    )

    client_type = models.CharField(
        max_length=20,
        choices=ClientTypeChoices.choices,
        default=ClientTypeChoices.ALL,
    )

    # Throttle / workload capacity fields
    weekly_capacity_hours = models.DecimalField(
        max_digits=5,
        decimal_places=1,
        null=True,
        blank=True,
        default=32.0,
        help_text="Productive hours per week (excludes meetings/admin). Default 32h.",
    )
    non_scout_weekly_hours = models.DecimalField(
        max_digits=5,
        decimal_places=1,
        null=True,
        blank=True,
        default=0,
        help_text=(
            "Hours/week of work not tracked in Scout."
            "Effective capacity = weekly_capacity_hours − non_scout_weekly_hours."
        ),
    )

    EMAIL_FIELD = "email"
    USERNAME_FIELD = "email"
    REQUIRED_FIELDS = ["username", "name"]

    def clean_image(self, value):
        return convert_to_webp(value, 20)

    objects: UserManager = UserManager()

    def clean_is_shopify_inventory(self, value):
        if value and not self.shopify_store_code:
            raise ValidationError("Must provide `Shopify Store Code`")
        return value

    def clean_additional_roles(self, value):
        return validate_additional_roles(value)

    def clean_additional_info(self, value):
        if value is None:
            return None
        if not isinstance(value, dict):
            raise DjangoValidationError("Must be an object/dict or null.")
        try:
            return UserAdditionalInfo(**value).to_storage()
        except PydanticValidationError as exc:
            raise DjangoValidationError(exc.errors()) from exc

    @property
    def is_email_verified(self) -> bool:
        return self.email_verified_at is not None

    @property
    def is_password_set(self) -> bool:
        return self.password != ""

    @property
    def is_superuser(self):
        return self.role == UserRoleChoices.SUPER_ADMIN

    @property
    def is_staff(self):
        return self.role in [UserRoleChoices.SUPER_ADMIN, UserRoleChoices.ADMIN]

    def __str__(self) -> str:
        return f"{self.name} <{self.get_role_display()}>"


class ClientUser(User):
    """
    a proxy model of User class that returns only the business clients (role=client)
    """

    objects = ClientManger()

    class Meta:
        proxy = True

    def save(self, *args, **kwargs) -> None:
        if not self.role or self.role != UserRoleChoices.CLIENT:
            self.role = UserRoleChoices.CLIENT
        return super().save(*args, **kwargs)


class Address(ModelMixin):
    user = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="addresses",
        blank=True,
        null=True,
    )
    name = models.CharField(
        max_length=255,
        blank=True,
        default="",
        help_text="Name of the person at this address",
    )
    phone = models.CharField(max_length=20, blank=True, default="")
    email = models.EmailField(blank=True, default="")
    address_line1 = models.CharField(max_length=255)
    address_line2 = models.CharField(max_length=255, blank=True, default="")
    city = models.CharField(max_length=255)
    state = models.CharField(max_length=100)
    postal_code = models.CharField(max_length=20)
    is_residential = models.BooleanField(blank=True, null=True)
    is_billing_address = models.BooleanField(default=False)
    is_shipping_address = models.BooleanField(default=False)
    is_default_billing_address = models.BooleanField(default=False)
    is_default_shipping_address = models.BooleanField(default=False)

    shipstation_address_id = models.CharField(max_length=255, blank=True, default="")

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["user"],
                condition=models.Q(is_default_billing_address=True),
                name="unique_default_billing_address",
            ),
            models.UniqueConstraint(
                fields=["user"],
                condition=models.Q(is_default_shipping_address=True),
                name="unique_default_shipping_address",
            ),
        ]
