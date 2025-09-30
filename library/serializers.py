from app.utils.mixins.serializers import BaseModelSerializer
from library.models import DesignAsset, Asset


class AssetSerializer(BaseModelSerializer):
    class Meta:
        model = Asset
        fields = "__all__"


class ListAssetSerializer(BaseModelSerializer):
    class Meta:
        model = Asset
        fields = ["id", "file_type", "file"]


class DesignAssetSerializer(BaseModelSerializer):
    class Meta:
        model = DesignAsset
        fields = ["id", "file_type", "file"]
