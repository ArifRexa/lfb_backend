from app.utils.mixins.serializers import BaseModelSerializer
from learning.models import Lesson


class LessonSerializer(BaseModelSerializer):
    class Meta:
        model = Lesson
        fields = "__all__"
