from app.utils.serializers import BaseModelSerializer
from preference.models import UserPreference


class UserPreferenceConfigSerializer(BaseModelSerializer):
    class Meta:
        model = UserPreference
        fields = "__all__"
