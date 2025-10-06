from django.contrib import admin

from learning.models import Lesson
from library.admin import AssetInline


@admin.register(Lesson)
class LessonAdmin(admin.ModelAdmin):
    list_display = ("name", "instructor", "is_subordinates")
    search_fields = ["name", "description"]
    list_filter = ["instructor", "is_subordinates"]
    inlines = [AssetInline]
