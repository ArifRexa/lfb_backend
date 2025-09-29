from django.contrib import admin
from .models import User
from django.contrib.auth.admin import UserAdmin as _UserAdmin
from django.utils.translation import gettext_lazy as _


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
