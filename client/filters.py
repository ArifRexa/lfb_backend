from app.utils.filters import BaseModelFilterSet
from client.models import BrandKit


class BrandKitFilterSet(BaseModelFilterSet):
    class Meta:
        model = BrandKit
        fields = ["user", "tone", "design_style"]
