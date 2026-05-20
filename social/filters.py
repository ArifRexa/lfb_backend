from social.models import Concept
from app.utils.filters import BaseModelFilterSet


class ConceptFilterSet(BaseModelFilterSet):
    class Meta:
        model = Concept
        fields = ["client", "batch", "status"]
