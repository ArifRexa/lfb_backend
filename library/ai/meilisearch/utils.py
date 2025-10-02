from drf_spectacular.utils import OpenApiParameter
from rest_framework.pagination import LimitOffsetPagination

from library.constants import AssetTypeChoices, FileTypeChoices


class MeiliSearchPagination(LimitOffsetPagination):
    default_limit = 10

    def paginate_queryset(self, queryset, request, view=None):
        self.count = queryset.get("estimatedTotalHits")
        self.offset = queryset.get("offset")
        self.limit = queryset.get("limit")
        self.request = request
        return queryset["hits"]


meilisearch_assets_query_params_schema = [
    OpenApiParameter(name="search", type=str),
    OpenApiParameter(name="limit", type=int),
    OpenApiParameter(name="offset", type=int),
    OpenApiParameter(name="enable_ai_search", type=bool),
    OpenApiParameter(name="asset_type", enum=AssetTypeChoices),
    OpenApiParameter(name="file_type", enum=FileTypeChoices),
    OpenApiParameter(name="show_similar", type=bool),
    OpenApiParameter(
        name="similar_for_id",
        type=int,
        description="ID of the doc for which similar results will be displayed",
    ),
]
