from django.contrib import admin, messages
from django.contrib.auth.forms import UserChangeForm, UserCreationForm
from .models import Address, ClientUser, User
from django.contrib.auth.admin import UserAdmin as _UserAdmin
from django.utils.translation import gettext_lazy as _
from django.core.exceptions import ValidationError
from inventory.models import Product


admin.site.register([Address])


class AdminUserCreationForm(UserCreationForm):
    class Meta(UserCreationForm.Meta):
        model = User
        fields = ("email", "username", "name")


class AdminUserChangeForm(UserChangeForm):
    class Meta(UserChangeForm.Meta):
        model = User
        fields = (
            "email",
            "username",
            "name",
            "image",
            "dob",
            "phone",
            "role",
            "dashboard_role",
            "superior",
            "company",
            "is_active",
            "groups",
            "user_permissions",
            "additional_info",
        )


class SubordinatesInline(admin.TabularInline):
    model = User
    extra = 0
    fk_name = "superior"
    verbose_name = "Subordinate"
    verbose_name_plural = "Subordinates"
    fields = ["id", "name", "username", "email", "role"]


@admin.register(User)
class UserAdmin(_UserAdmin):
    add_form = AdminUserCreationForm
    form = AdminUserChangeForm
    list_filter = ["role"]
    fieldsets = (
        (None, {"fields": ("username", "password")}),
        (
            _("Personal info"),
            {"fields": ("name", "email", "image", "dob")},
        ),
        (
            _("Permissions"),
            {
                "fields": (
                    "is_active",
                    "role",
                    "dashboard_role",
                    "superior",
                    "company",
                    "groups",
                    "user_permissions",
                    "additional_roles",
                    "additional_info",
                ),
            },
        ),
        (_("Important dates"), {"fields": ("last_login",)}),
    )
    search_fields = ["id", "name", "email", "phone"]
    autocomplete_fields = ["superior", "company"]
    list_display = ["id", "name", "phone", "email"]
    inlines = [SubordinatesInline]
    add_fieldsets = (
        (
            None,
            {
                "classes": ("wide",),
                "fields": ("email", "username", "name", "password1", "password2"),
            },
        ),
    )


@admin.register(ClientUser)
class ClientUserAdmin(UserAdmin):
    actions = ["sync_shopify_inventory_action"]
    fieldsets = (
        (None, {"fields": ("username", "password")}),
        (
            _("Personal info"),
            {"fields": ("name", "email", "image", "dob")},
        ),
        (
            _("Client Info"),
            {
                "fields": (
                    "billing_type",
                    "retainer_amount",
                    "revenue_type",
                    "is_shopify_inventory",
                    "shopify_store_code",
                    "additional_info",
                ),
            },
        ),
        (
            _("Permissions"),
            {
                "fields": (
                    "is_active",
                    "superior",
                    "company",
                ),
            },
        ),
        (_("Important dates"), {"fields": ("last_login",)}),
    )

    @admin.action(description="Sync Shopify products from Shopify")
    def sync_shopify_inventory_action(self, request, queryset):
        success_count = 0
        for client in queryset:
            try:
                Product.sync_shopify_inventory_for_client(client)
                success_count += 1
            except ValidationError as exc:
                self.message_user(
                    request,
                    f"Failed to sync {client}: {exc}",
                    level=messages.ERROR,
                )
            except Exception as exc:  # noqa: BLE001
                self.message_user(
                    request,
                    f"Unexpected error while syncing {client}: {exc}",
                    level=messages.ERROR,
                )
        if success_count:
            self.message_user(
                request,
                f"Shopify inventory synced for {success_count} client(s).",
                level=messages.SUCCESS,
            )
