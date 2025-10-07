from django.contrib import admin

from notification.models import Notification


class NotificationRecipientInline(admin.TabularInline):
    model = Notification.recipients.through
    extra = 1


@admin.register(Notification)
class NotificationAdmin(admin.ModelAdmin):
    list_display = ["id", "title", "message"]
    inlines = [
        NotificationRecipientInline,
    ]
