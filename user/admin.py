from django.contrib import admin
from .models import ClientUser, User
from django.contrib.auth.admin import UserAdmin as _UserAdmin
from django.utils.translation import gettext_lazy as _


class SubordinatesInline(admin.TabularInline):
    model = User
    extra = 0
    fk_name = "superior"
    verbose_name = "Subordinate"
    verbose_name_plural = "Subordinates"
    fields = ["id", "name", "username", "email", "role"]


@admin.register(User)
class UserAdmin(_UserAdmin):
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
                    "superior",
                    "groups",
                    "user_permissions",
                ),
            },
        ),
        (_("Important dates"), {"fields": ("last_login",)}),
    )
    search_fields = ["id", "name", "email", "phone"]
    autocomplete_fields = ["superior"]
    list_display = ["id", "name", "phone", "email"]
    inlines = [SubordinatesInline]


@admin.register(ClientUser)
class ClientUserAdmin(UserAdmin):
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
                    "is_shopify_inventory",
                    "shopify_store_code",
                ),
            },
        ),
        (
            _("Permissions"),
            {
                "fields": (
                    "is_active",
                    "superior",
                ),
            },
        ),
        (_("Important dates"), {"fields": ("last_login",)}),
    )
