from app.utils.serializers import BaseModelSerializer
from project.models.task import Section
# from project.serializers.task import TaskMiniSerializer


class SectionSerializer(BaseModelSerializer):
    class Meta:
        model = Section
        fields = "__all__"


class SectionMiniSerializer(BaseModelSerializer):
    class Meta:
        model = Section
        fields = ["id", "name"]