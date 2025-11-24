from app.utils.pagination import DummyPagination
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

    @decorators.action(
        methods=["get"],
        detail=False,
        url_path="catalog",
        pagination_class=DummyPagination,
    )
    def catalog(self, request, *args, **kwargs):
        catalog = [
            {
                "work_type": "Digital",
                "work_types": [
                    {"id": 11, "name": "Presentation"},
                    {"id": 10, "name": "Email Template"},
                    {"id": 9, "name": "Website"},
                ],
            },
            {
                "work_type": "Merchandise",
                "work_types": [
                    {"id": 8, "name": "Packaging"},
                    {"id": 7, "name": "Promotional Items"},
                    {"id": 6, "name": "Signage"},
                    {"id": 5, "name": "Apparel"},
                ],
                "merch_categories": [
                    {
                        "name": "Apparel",
                        "merch_types": [
                            {
                                "name": "T-Shirts",
                                "brands": [
                                    {
                                        "name": "ABC",
                                        "is_custom_input": False,
                                    },
                                    {
                                        "name": "Others",
                                        "is_custom_input": True,
                                    },
                                ],
                                "size_placeholder": "sm:5, md:7, lg:9, xl:11",
                                "is_custom_input": False,
                            },
                            {
                                "name": "Hats",
                                "brands": [],
                                "size_placeholder": "sm:5, md:7, lg:9, xl:11",
                            },
                            {
                                "name": "Fleece/Outwear",
                                "brands": [],
                                "size_placeholder": "sm:5, md:7, lg:9, xl:11",
                            },
                            {
                                "name": "Polos/Knits",
                                "brands": [],
                                "size_placeholder": "sm:5, md:7, lg:9, xl:11",
                            },
                            {
                                "name": "Uniforms",
                                "brands": [],
                                "size_placeholder": "sm:5, md:7, lg:9, xl:11",
                            },
                            {
                                "name": "Bags",
                                "brands": [],
                                "size_placeholder": "sm:5, md:7, lg:9, xl:11",
                            },
                            {
                                "name": "Accessories",
                                "brands": [],
                                "size_placeholder": "sm:5, md:7, lg:9, xl:11",
                            },
                        ],
                    }
                ],
            },
            {
                "work_type": "Design",
                "work_types": [
                    {"id": 4, "name": "Web Assets"},
                    {"id": 3, "name": "Social Graphics"},
                    {"id": 2, "name": "Print Design"},
                ],
            },
        ]
        return self.get_paginated_response(self.paginate_queryset(catalog))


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
