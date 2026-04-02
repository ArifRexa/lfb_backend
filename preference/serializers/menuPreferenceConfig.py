from app.utils.serializers import BaseModelSerializer
from preference.models import UserPreference


class MenuPreferenceConfigSerializer(BaseModelSerializer):
    class Meta:
        model = UserPreference
        fields = "__all__"
