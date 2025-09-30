from app.utils.mixins.serializers import BaseModelSerializer
from library.models import DesignAsset


class DesignAssetSerializer(BaseModelSerializer):
    class Meta:
        model = DesignAsset
        fields = "__all__"


class DesignAssetListSerializer(BaseModelSerializer):
    class Meta:
        model = DesignAsset
        fields = ["id", "file_type", "file"]
