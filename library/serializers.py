from django.contrib.contenttypes.models import ContentType
from app.utils.serializers import BaseModelSerializer, ContentTypeByNameSerializer
from library.models import DesignAsset, Asset


class AssetSerializer(BaseModelSerializer):
    content_type = ContentTypeByNameSerializer(required=False)

    class Meta:
        model = Asset
        fields = "__all__"


class ListAssetSerializer(BaseModelSerializer):
    content_type = ContentTypeByNameSerializer(required=False)

    class Meta:
        model = Asset
        fields = ["id", "file_type", "file", "content_type", "object_id"]


class DesignAssetSerializer(AssetSerializer):
    pass
