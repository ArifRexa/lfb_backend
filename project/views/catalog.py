from rest_framework import decorators, response
from app.utils.views import BaseModelViewSet
from project.filters import (
    DecorationMethodFilterSet,
    DeliveryMethodFilterSet,
    MerchItemFilterSet,
    WorkTypeFilterSet,
)
from project.models.catalog import DecorationMethod, DeliveryMethod, MerchItem, WorkType
from project.serializers.catalog import (
    DeliveryMethodSerializer,
    DecorationMethodSerializer,
    MerchItemSelectorSerializer,
    MerchItemSerializer,
    WorkTypeCatalogSerializer,
    WorkTypeSerializer,
)


class WorkTypeViewSet(BaseModelViewSet):
    queryset = WorkType.objects.order_by("name")
    serializer_class = WorkTypeSerializer
    http_method_names = ["get"]
    filterset_class = WorkTypeFilterSet

    @decorators.action(detail=True, methods=["get"], url_path="merch-items")
    def catalog(self, request, pk=None):
        work_type = (
            self.get_queryset()
            .prefetch_related(
                "merch_categories__items__sizes",
                "merch_categories__items__decorations__decoration_method",
            )
            .get(pk=pk)
        )

        payload = {
            "work_type": WorkTypeCatalogSerializer(work_type).data,
            "delivery_methods": DeliveryMethodSerializer(
                DeliveryMethod.objects.order_by("-is_default", "name"), many=True
            ).data,
        }
        return response.Response(payload)


class MerchItemViewSet(BaseModelViewSet):
    queryset = (
        MerchItem.objects.select_related(
            "category",
            "default_work_type",
            "default_delivery_method",
        )
        .prefetch_related("sizes", "decorations__decoration_method")
        .all()
    )
    serializer_class = MerchItemSerializer
    filterset_class = MerchItemFilterSet
    extra_search_fields = ["name", "sizing_notes"]
    action_serializers = {
        "selector": MerchItemSelectorSerializer,
    }

    @decorators.action(detail=False, methods=["get"], url_path="selector")
    def selector(self, request, *args, **kwargs):
        """Return lightweight merch item data (sizes + decoration options)."""
        queryset = self.filter_queryset(self.get_queryset())
        serializer = self.get_serializer(queryset, many=True)
        return response.Response(serializer.data)


class DecorationMethodViewSet(BaseModelViewSet):
    queryset = DecorationMethod.objects.order_by("name")
    serializer_class = DecorationMethodSerializer
    filterset_class = DecorationMethodFilterSet
    extra_search_fields = ["name", "description", "best_for"]


class DeliveryMethodViewSet(BaseModelViewSet):
    queryset = DeliveryMethod.objects.order_by("-is_default", "name")
    serializer_class = DeliveryMethodSerializer
    filterset_class = DeliveryMethodFilterSet
    extra_search_fields = ["name"]
