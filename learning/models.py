from django.contrib.contenttypes.fields import GenericRelation
from django.db import models

from app.utils.mixins.models import NameModelMixin


class UserLessonAssignment(models.Model):
    user = models.ForeignKey(
        "user.User",
        on_delete=models.CASCADE,
    )
    lesson = models.ForeignKey(
        "learning.Lesson",
        on_delete=models.CASCADE,
    )
    completed_at = models.DateTimeField(null=True, blank=True)


class Lesson(NameModelMixin):
    # file = models.FileField(upload_to="lessons/")
    description = models.TextField(default="", blank=True)
    instructor = models.ForeignKey(
        "user.User",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="instructor_lessons",
    )
    assigned_to = models.ManyToManyField(
        "user.User",
        through=UserLessonAssignment,
        help_text="Users this lesson is assigned to. If left blank, it will be assigned to all users if is_subordinates is False.",
        related_name="lessons",
    )
    is_subordinates = models.BooleanField(
        help_text="Is lesson assigned to `instructors` all subordinates?", default=True
    )

    assets = GenericRelation(
        "library.Asset",
        object_id_field="object_id",
        content_type_field="content_type",
        related_query_name="lessons",
    )
