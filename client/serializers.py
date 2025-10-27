from app.utils.serializers import BaseModelSerializer
from client.models import BrandKit


class BrandKitSerializer(BaseModelSerializer):
    class Meta:
        model = BrandKit
        fields = "__all__"
