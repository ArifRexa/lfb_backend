from app.utils.filters import BaseModelFilterSet
from library.models import Asset


class AssetFilterSet(BaseModelFilterSet):
    class Meta:
        model = Asset
        fields = [
            "content_type",
            "object_id",
        ]
