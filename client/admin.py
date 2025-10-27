from django.contrib import admin

from client.models import BrandKit, ClientProfile


@admin.register(ClientProfile)
class ClientProfileAdmin(admin.ModelAdmin):
    list_display = ("user", "company_name", "email")
    search_fields = ("user__username", "company_name", "email")


admin.site.register([BrandKit])
