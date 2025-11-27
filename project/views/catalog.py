from __future__ import annotations

from django.db.models import Prefetch
from rest_framework import decorators, response

from app.utils.pagination import DummyPagination
from app.utils.views import BaseModelViewSet
from project.filters import (
    DecorationMethodFilterSet,
    MerchItemFilterSet,
    WorkTypeFilterSet,
)
from project.models.catalog import (
    DecorationMethod,
    DeliveryMethod,
    MerchItem,
    MerchItemBrandSuggestion,
    WorkType,
)
from project.serializers.catalog import (
    DecorationMethodSerializer,
    DeliveryMethodSerializer,
    MerchItemBrandSuggestionSerializer,
    MerchItemSerializer,
    WorkTypeSerializer,
)


class WorkTypeViewSet(BaseModelViewSet):
    queryset = WorkType.objects.prefetch_related(
        Prefetch(
            "merch_items",
            queryset=MerchItem.objects.prefetch_related("decoration_methods", "brands"),
        ),
        "delivery_methods",
    ).order_by("name")
    serializer_class = WorkTypeSerializer
    filterset_class = WorkTypeFilterSet
    pagination_class = DummyPagination

    @decorators.action(
        methods=["get"],
        detail=False,
        url_path="catalog",
        pagination_class=DummyPagination,
    )
    def catalog(self, request, *args, **kwargs):
        """Return work types with their merch items, decoration methods, and brands."""
        queryset = self.filter_queryset(self.get_queryset())
        payload: list[dict] = []
        category_map: dict[str, dict] = {}

        for choice in WorkType.Category:
            category_map[choice.value] = {
                "name": choice.label,
                "value": choice.value,
                "work_types": [],
            }

        serializer_context = self.get_serializer_context()

        for work_type in queryset:
            merch_items = []
            for item in work_type.merch_items.all():
                merch_items.append(
                    {
                        "id": item.id,
                        "name": item.name,
                        "sizing_notes": item.sizing_notes,
                        "allow_brand_input": item.allow_brand_input,
                        "allow_size_input": item.allow_size_input,
                        "decoration_methods": DecorationMethodSerializer(
                            item.decoration_methods.all(),
                            many=True,
                            context=serializer_context,
                        ).data,
                        "brand_suggestions": MerchItemBrandSuggestionSerializer(
                            item.brands.all(),
                            many=True,
                            context=serializer_context,
                        ).data,
                    }
                )

            work_type_payload = {
                "id": work_type.id,
                "name": work_type.name,
                "description": work_type.description,
                "delivery_methods": DeliveryMethodSerializer(
                    work_type.delivery_methods.all(),
                    many=True,
                    context=serializer_context,
                ).data,
                "merch_items": merch_items,
            }
            category_map[work_type.category]["work_types"].append(work_type_payload)

        for category in WorkType.Category:
            entry = category_map[category.value]
            if entry["work_types"]:
                payload.append(entry)

        return response.Response(payload)


class MerchItemViewSet(BaseModelViewSet):
    queryset = (
        MerchItem.objects.select_related("work_type")
        .prefetch_related("decoration_methods", "brands")
        .order_by("name")
    )
    serializer_class = MerchItemSerializer
    filterset_class = MerchItemFilterSet
    extra_search_fields = ["name", "sizing_notes"]
    action_serializers = {
        "selector": MerchItemSerializer,
    }

    @decorators.action(detail=False, methods=["get"], url_path="selector")
    def selector(self, request, *args, **kwargs):
        """Return simplified merch item data for dropdowns."""
        queryset = self.filter_queryset(self.get_queryset())
        data = []
        for item in queryset:
            data.append(
                {
                    "id": item.id,
                    "name": item.name,
                    "sizing_notes": item.sizing_notes,
                    "allow_brand_input": item.allow_brand_input,
                    "allow_size_input": item.allow_size_input,
                    "work_type": item.work_type_id,
                    "decoration_methods": [
                        {"id": dm.id, "name": dm.name}
                        for dm in item.decoration_methods.all()
                    ],
                    "brands": [
                        {"id": brand.id, "name": brand.name}
                        for brand in item.brands.all()
                    ],
                }
            )
        return response.Response(data)


class DecorationMethodViewSet(BaseModelViewSet):
    queryset = DecorationMethod.objects.order_by("name")
    serializer_class = DecorationMethodSerializer
    filterset_class = DecorationMethodFilterSet
    extra_search_fields = ["name", "description", "best_for"]


class MerchItemBrandSuggestionViewSet(BaseModelViewSet):
    queryset = MerchItemBrandSuggestion.objects.select_related("merch_item").order_by(
        "name"
    )
    serializer_class = MerchItemBrandSuggestionSerializer
    filterset_fields = ["merch_item"]


class DeliveryMethodViewSet(BaseModelViewSet):
    queryset = DeliveryMethod.objects.all()
    serializer_class = DeliveryMethodSerializer
